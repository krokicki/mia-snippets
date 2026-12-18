"""Chosen channels of an OME-Zarr image (Zarr v2, OME-NGFF 0.1-0.4) whose store is a directory inside a zip.

The url is one level array of one image: `<zip url>::<image dir>/<level>/.zarray` (or the array's directory). In an
HCS plate zipped as `<name>.zarr`, an image is a field of view, `<name>.zarr/<row>/<column>/<fov>`. The image
group's `.zattrs` gives the axis order and the level's scale (`multiscales`) and the channels' names
(`omero.channels`). The array is presented at one timepoint (`params.t`) and with the channels `params.channel`
names, by index or by name: one channel without a c axis, a list of them as the c axis. A label channel stored as
floats holding whole numbers is presented as integers with `params.ids`. Several urls, or a glob over the `.zarray`
members of a plate, are the images of one array when each is one z plane deep: plane k is the k-th image.
"""
import itertools
import json
import operator
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-zip-channels-i814"
STORED_AXES = "tczyx"                            # letters an OME-Zarr axis name may map to; t is taken by params.t
NGFF_01_AXES = "tczyx"                           # OME-NGFF 0.1 / 0.2: every array is 5D in this order
CACHE_BYTES = 256 << 20                          # decoded chunks kept per opened array (most recently used)
FETCHES = 4                                      # chunk members of one read staged at once
LISTED = 40                                      # arrays, images or channels an error lists at most
NM_PER_UNIT: dict[str, float] = {                # OME-NGFF 0.4 space units (UDUNITS-2 names) this snippet converts
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": imagecodecs.blosc_decode,
    "zstd": imagecodecs.zstd_decode,
}


class _Image:
    """One level array of one image inside a zip: its `.zarray`, which of its chunk members the zip holds, and
    what the image group's `.zattrs` says about it (axes, voxel size, channel names)."""

    def __init__(self, io: IO, url: str, names: set[str]):
        self.url = _array_url(url)
        self.zip_url, _, self.prefix = self.url.partition("::")
        self._io, self._names = io, names
        if f"{self.prefix}/.zarray" not in names:
            raise FileNotFoundError(_no_array(self.zip_url, self.prefix, names))
        meta = _json(io, f"{self.url}/.zarray")
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v2")
        self.shape = tuple(int(n) for n in meta["shape"])
        self.chunks = tuple(int(n) for n in meta["chunks"])
        if not self.shape or len(self.chunks) != len(self.shape) or min(self.chunks) < 1:
            raise ValueError(f"{self.url}: shape {self.shape} with chunks {self.chunks}")
        self.stored = np.dtype(meta["dtype"])       # as in the chunks, byte order included
        if self.stored.kind not in "biuf":
            raise ValueError(f"{self.url}: dtype {meta['dtype']!r} is not a plain bool, integer or float type")
        if meta.get("filters"):
            raise ValueError(f"{self.url}: filters {meta['filters']!r} are not supported")
        compressor = meta.get("compressor")
        if compressor is not None and compressor.get("id") not in DECODERS:
            raise ValueError(f"{self.url}: compressor {compressor.get('id')!r} is not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] | None = DECODERS[compressor["id"]] if compressor else None
        self.order: str = meta.get("order", "C")
        if self.order not in ("C", "F"):
            raise ValueError(f"{self.url}: order {self.order!r}")
        self.separator: str = meta.get("dimension_separator") or "."
        self.native = self.stored.newbyteorder("=")
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.native)[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.native)[()]
        group, _, level = self.prefix.rpartition("/")
        self.group = f"{self.zip_url}::{group}"
        attrs = _json(io, f"{self.group}/.zattrs") if group and f"{group}/.zattrs" in names else {}
        self.axes, self.voxel_size_nm = _ngff(attrs, self.group, level, self.url, self.shape)
        self.size = dict(zip(self.axes, self.shape))
        self.channel_names = _channel_names(attrs, self.size.get("c"))

    def channels(self) -> str:
        """The channels as an error lists them: `0 'Phase3D', 1 'Nucl'`, or the index range when they have no names."""
        n = self.size["c"]
        if self.channel_names is None:
            return f"0..{n - 1} (the image group's .zattrs names no omero.channels for them)"
        shown = ", ".join(f"{i} {_shown(name)}" for i, name in enumerate(self.channel_names[:LISTED]))
        return shown + (f", ... ({n} channels)" if n > LISTED else "")

    def channel(self, want: object) -> int:
        """The index on the stored c axis of the channel a binding names by index or by its omero label."""
        if "c" not in self.size:
            raise ValueError(f"params.channel {want!r} given, but {self.url} has no channel axis "
                             f"({self.axes} {list(self.shape)})")
        if isinstance(want, bool) or not isinstance(want, (int, str)):
            raise ValueError(f"params.channel must be a channel index, a channel name or a list of those, got "
                             f"{want!r}; the channels of {self.url} are: {self.channels()}")
        if isinstance(want, int):
            if not 0 <= want < self.size["c"]:
                raise ValueError(f"params.channel {want} is not a channel index of {self.url}; its channels are: "
                                 f"{self.channels()}")
            return want
        found = [i for i, name in enumerate(self.channel_names or []) if name == want]
        if len(found) != 1:
            raise ValueError(f"params.channel {want!r} names {'several' if found else 'no'} channel"
                             f"{'s' if found else ''} of {self.url}; its channels are: {self.channels()}"
                             + (" (name it by index)" if found else ""))
        return found[0]

    def take(self, picks: list[np.ndarray], cache: "_Cache") -> np.ndarray:
        """The stored voxels at the cross product of `picks`, one array of indices per stored dimension. Only the
        chunks that hold one of them are read; a chunk the zip has no member for is fill_value."""
        out = np.full([len(p) for p in picks], self.fill, self.native)
        groups: list[list[tuple[int, np.ndarray, np.ndarray]]] = []   # per dimension: (chunk, places in out, in chunk)
        for p, c in zip(picks, self.chunks):
            of = p // c
            groups.append([(int(k), np.flatnonzero(of == k), p[of == k] - k * c) for k in np.unique(of)])
        combos = [combo for combo in itertools.product(*groups)
                  if self._key([k for k, _, _ in combo]) in self._names]
        self._stage([self._key([k for k, _, _ in combo]) for combo in combos], cache)
        for combo in combos:
            chunk = self._chunk(self._key([k for k, _, _ in combo]), cache)
            out[_index([dst for _, dst, _ in combo])] = chunk[_index([src for _, _, src in combo])]
        return out

    def _key(self, cidx: list[int]) -> str:
        return f"{self.prefix}/{self.separator.join(str(k) for k in cidx)}"

    def _stage(self, keys: list[str], cache: "_Cache") -> None:
        """Stage the chunk members a read needs that are not decoded yet, a few at once: each is its own request."""
        _stage(self._io, [f"{self.zip_url}::{k}" for k in keys if (self.zip_url, k) not in cache.chunks])

    def _chunk(self, key: str, cache: "_Cache") -> np.ndarray:
        """One decoded chunk, always of the full chunk shape, as Zarr v2 stores it."""
        kept = cache.get((self.zip_url, key))
        if kept is not None:
            return kept
        data = _member(self._io, f"{self.zip_url}::{key}")
        if self.decode is not None:
            data = self.decode(data)
        size = int(np.prod(self.chunks)) * self.stored.itemsize
        if len(data) != size:
            raise ValueError(f"{self.zip_url}::{key}: {len(data)} bytes decoded, a {self.stored} chunk of "
                             f"{self.chunks} holds {size}")
        chunk = np.frombuffer(data, self.stored).reshape(self.chunks, order=self.order).astype(self.native, copy=False)
        cache.put((self.zip_url, key), chunk)
        return chunk


class _Cache:
    """Decoded chunks of one opened array, most recently used last; the last one is always kept."""

    def __init__(self) -> None:
        self.chunks: dict[tuple[str, str], np.ndarray] = {}

    def get(self, key: tuple[str, str]) -> np.ndarray | None:
        if key in self.chunks:
            self.chunks[key] = self.chunks.pop(key)
        return self.chunks.get(key)

    def put(self, key: tuple[str, str], chunk: np.ndarray) -> None:
        self.chunks[key] = chunk
        while len(self.chunks) > 1 and sum(c.nbytes for c in self.chunks.values()) > CACHE_BYTES:
            del self.chunks[next(iter(self.chunks))]


class _Channels:
    """The images at one timepoint and the chosen channels: one image as stored on z, y and x, or several images
    of one z plane each as the planes of one array."""

    def __init__(self, images: list[_Image], t: int | None, channel: object, ids: bool):
        self._images, first = images, images[0]
        self._stack = len(images) > 1
        if self._stack:
            _same_grid(images)
        self._t = _timepoint(first, t)
        listed = isinstance(channel, (list, tuple))
        if listed and (not channel or len({json.dumps(c) for c in channel}) != len(channel)):
            raise ValueError(f"params.channel {channel!r} must list each channel once, and at least one; the "
                             f"channels of {first.url} are: {first.channels()}")
        if channel is None and first.size.get("c", 1) > 1:
            raise ValueError(
                f"{first.url} has {first.size['c']} channels ({first.axes} {list(first.shape)}), and image and "
                f"label channels may share an array: set params.channel to one channel, by index or by name, "
                f"(presented without a c axis) or to a list of them (the c axis, in that order). The channels "
                f"are: {first.channels()}")
        wanted = list(channel) if listed else [0 if channel is None else channel]
        # by name a channel is looked up in each image, by index it is the same index in all of them
        self._chosen: list[list[int]] = [[im.channel(w) if "c" in im.size or channel is not None else 0
                                          for w in wanted] for im in images]
        if self._stack and any([im.channel_names[c] if im.channel_names else None for c in chosen]
                               != [first.channel_names[c] if first.channel_names else None for c in self._chosen[0]]
                               for im, chosen in zip(images, self._chosen)):
            raise ValueError(f"params.channel {channel!r} is not the same channels in every image: "
                             + _images_shown(images, lambda im: im.channels()))
        keep_c = listed and "c" in first.size
        fixed = {"t"} | (set() if keep_c else {"c"}) | ({"z"} if self._stack else set())
        self.axes = "".join(a for a in first.axes if a not in fixed)
        if self._stack:     # the images are the planes: z goes where the stored z was, else before y and x
            at = first.axes.index("z") - sum(a in fixed for a in first.axes[:first.axes.index("z")]) \
                if "z" in first.size else min(self.axes.index("y"), self.axes.index("x"))
            self.axes = self.axes[:at] + "z" + self.axes[at:]
        size = {**first.size, "c": len(wanted), "z": len(images) if self._stack else first.size.get("z")}
        self.shape: tuple[int, ...] = tuple(size[a] for a in self.axes)
        self._ids = ids and first.stored.kind == "f"
        if ids and "c" in self.axes:
            raise ValueError(f"params.ids presents one label channel as integer ids, without a c axis; "
                             f"params.channel {channel!r} is a list, which is presented as the c axis. Name "
                             f"the one label channel. The channels of {first.url} are: {first.channels()}")
        # a label is of an integer type: whole numbers stored as floats become the signed integers of that width
        self.dtype = np.dtype(f"i{first.stored.itemsize}") if self._ids else first.native
        voxel = {a: v for a, v in (first.voxel_size_nm or {}).items() if not (self._stack and a == "z")}
        self.voxel_size_nm: dict[str, float] | None = voxel or None    # a plane per image has no size along z
        self.access = "plane" if all(im.chunks[im.axes.index(a)] >= im.size[a] for im in images for a in "yx") \
            else "chunk"
        self._cache = _Cache()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = {a: np.arange(n)[s] if isinstance(s, slice) else np.array([range(n)[operator.index(s)]])
                 for a, s, n in zip(self.axes, sels, self.shape)}   # an int out of range raises IndexError, like numpy
        planes = [int(k) for k in picks["z"]] if self._stack else [0]
        inner = [a for a in self.axes if not (self._stack and a == "z")]
        blocks = []
        for k in planes:
            image, chosen = self._images[k], np.asarray(self._chosen[k])
            stored = [np.array([self._t]) if a == "t" else chosen[picks["c"]] if a == "c" and "c" in picks
                      else chosen[:1] if a == "c" else np.array([0]) if a == "z" and self._stack else picks[a]
                      for a in image.axes]
            if any(len(p) == 0 for p in stored):
                block = np.empty([len(p) for p in stored], image.native)
            else:
                block = image.take(stored, self._cache)
            blocks.append(block.reshape([len(picks[a]) for a in inner]))
        if self._stack:
            at = self.axes.index("z")
            block = np.stack(blocks, axis=at) if blocks else \
                np.empty([len(picks[a]) for a in self.axes], self._images[0].native)
        else:
            block = blocks[0]
        block = block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]
        return self._whole(block) if self._ids else block

    def _whole(self, block: np.ndarray) -> np.ndarray:
        """Float voxels as integer ids; a value that is not a whole number of the integer type is not an id."""
        limit = 2.0 ** (8 * self.dtype.itemsize - 1)    # a power of two: exact in every float type
        bad = ~(np.isfinite(block) & (block == np.rint(block)) & (block >= -limit) & (block < limit))
        if bad.any():
            first = self._images[0]
            raise ValueError(
                f"params.ids: the channel read holds values that are not whole numbers of {self.dtype} (e.g. "
                f"{block[bad].flat[0]!r}, {int(bad.sum())} of {block.size} voxels read), so it is not a label "
                f"channel of ids stored as floats. The channels of {first.url} are: {first.channels()}")
        return block.astype(self.dtype)


def _index(parts: list[np.ndarray]) -> tuple:
    """Indices along each dimension as one index of their cross product: slices where every run is contiguous."""
    if all(len(p) and p[-1] - p[0] == len(p) - 1 and (len(p) == 1 or np.all(np.diff(p) == 1)) for p in parts):
        return tuple(slice(int(p[0]), int(p[-1]) + 1) for p in parts)
    return np.ix_(*parts)


def _array_url(url: str) -> str:
    """`<zip url>::<array dir>` from that url, with a trailing slash or not, or from its `.zarray` member's url."""
    zip_url, sep, member = url.partition("::")
    member = member.strip("/")
    member = member[:-len(".zarray")].rstrip("/") if member == ".zarray" or member.endswith("/.zarray") else member
    if not sep or not zip_url or not member:
        raise ValueError(f"{url}: the url must be <zip url>::<image dir>/<level>/.zarray, a level array of an "
                         "OME-Zarr image that is a directory of a zip (or a glob over such members)")
    return f"{zip_url}::{member}"


def _no_array(zip_url: str, prefix: str, names: set[str]) -> str:
    """What to say of a url that names no array: the arrays the zip does hold, those under the url first."""
    arrays = sorted(n[:-len("/.zarray")] for n in names if n.endswith("/.zarray"))
    under = [a for a in arrays if a.startswith(prefix + "/")]
    shown = (under + [a for a in arrays if a not in set(under)])[:LISTED]
    if not arrays:
        return (f"{zip_url}::{prefix}/.zarray is not a member of the zip, which holds no Zarr v2 array at all (no "
                ".zarray member): this snippet reads Zarr v2 stores that are directories of a zip")
    return (f"{zip_url}::{prefix}/.zarray is not a member of the zip: the url must name one level array "
            f"(<image dir>/<level>/.zarray), not a plate, well or image group. The zip holds {len(arrays)} Zarr v2 "
            f"array{'s' if len(arrays) != 1 else ''}"
            f"{f', {len(under)} of them under this url' if under else ''}: "
            + ", ".join(shown) + (", ..." if len(arrays) > len(shown) else ""))


def _stage(io: IO, urls: list[str]) -> None:
    """Stage members side by side, FETCHES at once: a member is a request of its own, and a slow host answers
    several in the time of one. One member alone is left to the read that needs it."""
    if len(urls) > 1:
        with ThreadPoolExecutor(min(FETCHES, len(urls))) as pool:
            list(pool.map(io.fetch, urls))


def _member(io: IO, url: str) -> bytes:
    """The whole member, staged: its own bytes in one request (several for a long one), stored or deflated, with
    the zip's CRC checked; none when the dataset cache holds it."""
    return Path(io.fetch(url)).read_bytes()


def _json(io: IO, url: str) -> dict:
    doc = json.loads(_member(io, url))
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _shown(text: object) -> str:
    """A string a file states, quoted and cut for an error message."""
    text = str(text)
    return repr(text if len(text) <= 80 else text[:80] + "...")


def _channel_names(attrs: dict, n: int | None) -> list[str] | None:
    """The `label` of each of the image's `omero.channels`, when they are one per channel of the array."""
    omero = attrs.get("omero")
    listed = omero.get("channels") if isinstance(omero, dict) else None
    if n is None or not isinstance(listed, list) or len(listed) != n:
        return None
    return [str(c.get("label", "")) if isinstance(c, dict) else "" for c in listed]


def _ngff(attrs: dict, group: str, level: str, url: str, shape: tuple[int, ...]) -> tuple[str, dict[str, float] | None]:
    """(stored axes, voxel size in nm or None) of the level array `level` from its image group's `.zattrs`."""
    entries = attrs.get("multiscales")
    found = [(m, d) for m in entries if isinstance(m, dict) for d in m.get("datasets") or []
             if isinstance(d, dict) and str(d.get("path", "")).strip("/") == level] if isinstance(entries, list) else []
    image, dataset = found[0] if found else ({}, {})
    listed = image.get("axes")
    if isinstance(listed, list) and listed:
        names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in listed]
        if any(len(n) != 1 or n not in STORED_AXES for n in names) or len(set(names)) != len(names):
            raise ValueError(f"{group}/.zattrs: multiscales axes {names} are not distinct names from {STORED_AXES}")
        axes = "".join(names)
        if len(axes) != len(shape):
            raise ValueError(f"{group}/.zattrs: multiscales axes {axes!r} do not give one axis per dimension of "
                             f"{url} {list(shape)}")
    elif len(shape) == len(NGFF_01_AXES):
        axes = NGFF_01_AXES     # 0.1 / 0.2 name no axes: always tczyx. Also a rank-5 array with no group metadata
    else:
        raise ValueError(f"{group}/.zattrs names no multiscales axes for dataset {level!r}, and {url} has rank "
                         f"{len(shape)} {list(shape)}: only a rank-5 array is read without them (as {NGFF_01_AXES})")
    if not {"y", "x"} <= set(axes):
        raise ValueError(f"{group}/.zattrs: multiscales axes {axes!r} have no y and x")
    units = [a.get("unit") if isinstance(a, dict) else None for a in listed] if isinstance(listed, list) else []
    return axes, _voxel_nm(axes, units, [dataset.get("coordinateTransformations"),
                                         image.get("coordinateTransformations")])


def _voxel_nm(axes: str, units: list, transforms: list[object]) -> dict[str, float] | None:
    """The level's `scale` (times the multiscale's own, when it has one) in nm for each spatial axis. None when no
    scale is stated (`identity` states none), one is malformed or not positive, or a spatial axis has no length
    unit this snippet converts. `translation` is not read."""
    scale, found = [1.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                s = tr.get("scale")
                if (not isinstance(s, list) or len(s) != len(axes)
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s)):
                    return None     # a scale given as a path to a binary file, or of another rank
                scale, found = [a * float(b) for a, b in zip(scale, s)], True
    if not found or len(units) != len(axes):
        return None
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(axes, scale, units) if a in "zyx"}
    return voxel if voxel and all(v > 0 for v in voxel.values()) else None


def _timepoint(image: _Image, t: int | None) -> int:
    """The index read on the time axis: params.t, or 0 when the axis has one entry or the array has none."""
    if "t" not in image.size:
        if t is not None:
            raise ValueError(f"params.t {t} given, but {image.url} has no time axis ({image.axes} {list(image.shape)})")
        return 0
    n = image.size["t"]
    if t is None:
        if n != 1:
            raise ValueError(f"{image.url} has {n} timepoints ({image.axes} {list(image.shape)}); set params.t "
                             f"(0..{n - 1}, the same on a raw and its labels, with a reason in the binding)")
        return 0
    if not 0 <= t < n:
        raise ValueError(f"params.t {t} is outside the {n} timepoints of {image.url} (0..{n - 1}; {image.axes} "
                         f"{list(image.shape)})")
    return t


def _images_shown(images: list[_Image], what: Callable[[_Image], str]) -> str:
    shown = "; ".join(f"{im.prefix}: {what(im)}" for im in images[:LISTED])
    return shown + (f"; ... ({len(images)} images)" if len(images) > LISTED else "")


def _same_grid(images: list[_Image]) -> None:
    """Several images are one array only as its planes: each one z plane deep, all on one grid and of one type."""
    first = images[0]
    def grid(im: _Image) -> tuple:
        return im.axes, im.shape, im.stored.newbyteorder("=")
    if any(im.size.get("z", 1) != 1 for im in images) or any(grid(im) != grid(first) for im in images):
        raise ValueError(
            f"{len(images)} urls: several images are presented as the planes of one array (z = the image, in "
            "url order) only when each has one z plane and all have the same axes, shape and dtype. Bind an image "
            "with more z planes, or images that differ, one url per binding entry. The images are: "
            + _images_shown(images, lambda im: f"{im.axes} {list(im.shape)} {im.stored.newbyteorder('=')}"))


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} needs a url: <zip url>::<image dir>/<level>/.zarray")
    t, channel, ids = src.params.get("t"), src.params.get("channel"), src.params.get("ids", False)
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be an integer index on the time axis, got {t!r}")
    if not isinstance(ids, bool):
        raise ValueError(f"params.ids must be true or false, got {ids!r}")
    urls = list(dict.fromkeys(_array_url(u) for url in src.urls for u in io.expand(url)))
    listings: dict[str, set[str]] = {}          # zip url -> its members' names, read once
    metadata = []                               # the .zarray and .zattrs members the images are opened from
    for url in urls:
        zip_url, _, prefix = url.partition("::")
        if zip_url not in listings:
            listings[zip_url] = set(io.list(zip_url))
        group = prefix.rpartition("/")[0]
        metadata += [f"{zip_url}::{m}" for m in (f"{prefix}/.zarray", f"{group}/.zattrs") if m in listings[zip_url]]
    _stage(io, list(dict.fromkeys(metadata)))
    return _Channels([_Image(io, url, listings[url.partition("::")[0]]) for url in urls], t, channel, ids)
