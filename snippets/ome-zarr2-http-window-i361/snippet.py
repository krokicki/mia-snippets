"""One resolution level of an OME-Zarr v2 image (NGFF 0.4 multiscales) at a plain HTTP(S) URL, optionally cut to
the box it shares with another level array, placed by both groups' `coordinateTransformations`.

The URL is a level array's directory or its `.zarray` object (`<image group>/s0/.zarray`). The group one directory
up names the array's axes, its scale and its translation (`.zattrs` `multiscales`). With `params.window`, the url
of a level array of another image, the array is presented as the part of it that lies inside that other array:
a volume windowed by a small annotated crop has the crop's shape, and the crop windowed by the volume is checked
against it, so the two pair voxel for voxel. Both must have the same scale and lie a whole number of voxels apart.

A group that carries the CellMap annotation attributes (`cellmap.annotation.annotation_type.encoding`) names a
value for voxels nobody annotated (`unknown`, 255): those read as 0, since they are not an object or a class.

Chunk keys are derived from `.zarray`, so a store with no directory index (an S3 bucket over https) works; a chunk
object the server answers 404 for is an unwritten chunk and reads as `fill_value`.
"""
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-window-i361"
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
WHOLE = 1e-3                                     # how far from a whole number of voxels a shift may be
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
Placement = tuple[tuple[float, ...], tuple[float, ...]]     # (scale, translation), one number per stored axis


class _Level:
    """`.zarray` of one level array, and what its group's `.zattrs` says: the axes, every level's scale and
    translation, and the CellMap value for unannotated voxels."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            inside = _level_paths(_json(io, f"{self.url}/.zattrs") or {})
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    "OME-Zarr v2 image (<image group>/s0 or <image group>/s0/.zarray), not the "
                                    "group and not a Zarr v3 array (zarr.json)"
                                    + (f". {self.url} is an image group; its level arrays are {inside}"
                                       if inside else ""))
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
        fill = meta.get("fill_value")
        self.fill = np.zeros((), self.stored.newbyteorder("="))[()] if fill is None else \
            np.array(float(fill) if isinstance(fill, str) else fill).astype(self.stored.newbyteorder("="))[()]

        self.group, _, self.path = self.url.rpartition("/")
        attrs = _json(io, f"{self.group}/.zattrs") or {}
        self.axes, self.units, self.levels = _multiscale(attrs, self.group, self.path, len(self.shape))
        self.placement: Placement | None = self.levels[self.path]
        self.unknown = _unknown(attrs, self.group, self.stored)

    def nm(self, placement: Placement | None) -> dict[str, tuple[float, float]] | None:
        """{spatial axis: (scale, translation) in nm} of one of the group's levels; None when the level has no
        positive scale or a spatial axis has no length unit this snippet knows."""
        if placement is None:
            return None
        out = {a: (s * NM_PER_UNIT.get(str(u), 0.0), t * NM_PER_UNIT.get(str(u), 0.0))
               for a, u, s, t in zip(self.axes, self.units, *placement) if a in "zyx"}
        return out if all(s > 0 for s, _ in out.values()) else None

    def offers(self) -> str:
        """The group's levels with their scale and translation, for an error the binding's author chooses from."""
        rows = []
        for path, placement in self.levels.items():
            nm = self.nm(placement)
            rows.append(f"{path} (no scale in nm)" if nm is None else
                        f"{path} scale {_per_axis(nm, 0)} nm, translation {_per_axis(nm, 1)} nm")
        return f"{self.group} has the levels " + "; ".join(rows)


class _WindowedArray:
    def __init__(self, io: IO, level: _Level, window: _Level | None):
        self._io, self._m = io, level
        self.axes = level.axes
        self.dtype = level.stored.newbyteorder("=")
        size, chunk = dict(zip(level.axes, level.shape)), dict(zip(level.axes, level.chunks))
        self.access = "plane" if all(chunk[a] >= size[a] for a in "yx") else "chunk"
        nm = level.nm(level.placement)
        self.voxel_size_nm: dict[str, float] | None = {a: s for a, (s, _) in nm.items()} if nm else None
        # the stored index of the presented array's voxel 0, and the presented shape
        self._lo, self.shape = ((0,) * len(level.shape), level.shape) if window is None else _box(level, window)
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._stored([l + o for l, o in zip(lo, self._lo)], [h + o for h, o in zip(hi, self._lo)])
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _stored(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the stored array; chunks that were never written are fill_value, and the CellMap
        `unknown` value reads as 0."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(lo, hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, m.chunks, lo, hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = chunk[tuple(src)]
        if m.unknown is not None:
            out[out == m.unknown] = 0
        return out

    def _chunk(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded chunk (always the full chunk shape, as Zarr v2 stores it), or None when it was never written."""
        m = self._m
        key = m.separator.join(str(k) for k in cidx)
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        data = _body(self._io, f"{m.url}/{key}")
        if data is None:
            self._missing.add(key)
            return None
        if m.decode is not None:
            data = m.decode(data)
        if len(data) != int(np.prod(m.chunks)) * m.stored.itemsize:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds "
                             f"{int(np.prod(m.chunks)) * m.stored.itemsize}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        self._cache[key] = chunk
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk


def _array_url(url: str) -> str:
    """The array directory's url without a trailing slash, from the directory url or its `.zarray` url."""
    url = url.rstrip("/")
    return url[:-len("/.zarray")] if url.endswith("/.zarray") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in a Zarr store: this key was never written)."""
    try:
        try:
            with io.open(url) as fh:
                return fh.read()
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the object whole
            return io.fetch(url).read_bytes()
    except Exception as e:      # io raises its HTTP client's status error; 404 is the only status read as absence
        if getattr(getattr(e, "response", None), "status_code", None) == 404:
            return None
        raise


def _json(io: IO, url: str) -> dict | None:
    data = _body(io, url)
    if data is None:
        return None
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _numbers(value: object, rank: int) -> list[float] | None:
    """A list of `rank` numbers, else None."""
    if (not isinstance(value, list) or len(value) != rank
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
        return None
    return [float(v) for v in value]


def _placement(transforms: list[object], rank: int) -> Placement | None:
    """(scale, translation) per stored axis of one level: its own `coordinateTransformations` and then the
    multiscale's, applied in that order as NGFF 0.4 says. None when there is no scale, or a transformation is not
    a `scale`, `translation` or `identity` with its numbers written in the attributes."""
    scale, shift, found = [1.0] * rank, [0.0] * rank, False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "identity":
                continue
            values = _numbers(tr.get(kind), rank) if kind in ("scale", "translation") else None
            if values is None:
                return None
            if kind == "scale":
                scale = [a * b for a, b in zip(scale, values)]
                shift = [a * b for a, b in zip(shift, values)]
                found = True
            else:
                shift = [a + b for a, b in zip(shift, values)]
    return (tuple(scale), tuple(shift)) if found else None


def _level_paths(attrs: dict) -> list[str]:
    """The dataset paths of every multiscale in a group's `.zattrs`."""
    multiscales = attrs.get("multiscales")
    return [str(ds.get("path")).strip("/") for ms in (multiscales if isinstance(multiscales, list) else [])
            if isinstance(ms, dict) for ds in ms.get("datasets") or [] if isinstance(ds, dict)]


def _multiscale(attrs: dict, group: str, path: str, rank: int) -> tuple[str, list[str | None],
                                                                        dict[str, Placement | None]]:
    """(axes, each axis's unit, {level path: placement}) from the group's multiscale whose `datasets` name the
    array's directory `path`."""
    multiscales = attrs.get("multiscales")
    paths = _level_paths(attrs)
    for ms in [ms for ms in multiscales if isinstance(ms, dict)] if isinstance(multiscales, list) else []:
        datasets = [ds for ds in ms.get("datasets") or [] if isinstance(ds, dict)]
        names = [str(ds.get("path")).strip("/") for ds in datasets]
        if path not in names:
            continue
        axes, units = _axes(ms.get("axes"), rank, group)
        levels = {n: _placement([ds.get("coordinateTransformations"), ms.get("coordinateTransformations")], rank)
                  for n, ds in zip(names, datasets)}
        return axes, units, levels
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}: the url must be a level array "
                     f"directly inside an OME-Zarr v2 image group. " +
                     (f"This group's levels are {paths}" if paths else "This group has no multiscales (it is not an "
                      "image group; an image group is the directory whose .zattrs holds 'multiscales')"))


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names)."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple("czyx") for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named c, z, y, x "
                         f"with y and x among them; {NAME} reads no other axes (a t axis is read by ome-zarr2-http, "
                         "one timepoint at a time)")
    return "".join(names), units


def _unknown(attrs: dict, group: str, stored: np.dtype) -> int | None:
    """The value the group's CellMap annotation encoding gives to voxels that were not annotated, when the array
    can hold it; None for a group without that encoding."""
    node: object = attrs
    for key in ("cellmap", "annotation", "annotation_type", "encoding"):
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict):
        return None
    if node.get("absent", 0) != 0:
        raise ValueError(f"{group}/.zattrs cellmap annotation encoding {node!r}: 'absent' is not 0, and 0 is the "
                         "only value the harness reads as not annotated")
    unknown = node.get("unknown")
    if isinstance(unknown, bool) or not isinstance(unknown, int) or unknown == 0 or stored.kind not in "iu":
        return None
    info = np.iinfo(stored)
    return unknown if info.min <= unknown <= info.max else None


def _per_axis(nm: dict[str, tuple[float, float]], i: int) -> str:
    return " ".join(f"{a} {v[i]:g}" for a, v in nm.items())


def _fits(a: dict[str, tuple[float, float]] | None, b: dict[str, tuple[float, float]] | None) -> dict[str, int] | None:
    """{spatial axis of a: the index in `a` of `b`'s voxel 0} when both have the same scale on every spatial axis
    of `a` and lie a whole number of voxels apart; else None."""
    if a is None or b is None or not set(a) <= set(b):
        return None
    shift = {}
    for axis, (scale, at) in a.items():
        other, other_at = b[axis]
        voxels = (other_at - at) / scale
        if abs(other - scale) > 1e-6 * scale or abs(voxels - round(voxels)) > WHOLE:
            return None
        shift[axis] = int(round(voxels))
    return shift


def _box(level: _Level, window: _Level) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(stored index of the first voxel, shape) of the part of `level` that lies inside `window`."""
    shift = _fits(level.nm(level.placement), window.nm(window.placement))
    if shift is None:
        pairs = [f"{p} with window {q}" for p, a in level.levels.items() for q, b in window.levels.items()
                 if _fits(level.nm(a), window.nm(b)) is not None]
        raise ValueError(
            f"{level.url} (axes {level.axes}) cannot be windowed by params.window {window.url} (axes {window.axes}): "
            "the two need a scale and a translation for every spatial axis of the array, the same scale, and "
            f"translations a whole number of voxels apart. {level.offers()}. {window.offers()}. "
            + (f"Levels that fit each other: {'; '.join(pairs)}" if pairs else "No pair of their levels fits"))
    sizes = dict(zip(window.axes, window.shape))
    lo, shape = [], []
    for axis, n in zip(level.axes, level.shape):
        first = max(shift[axis], 0) if axis in shift else 0
        last = min(shift[axis] + sizes[axis], n) if axis in shift else n
        if last <= first:
            raise ValueError(f"{level.url} and params.window {window.url} do not overlap: on {axis} the window "
                             f"covers voxels {shift[axis]} to {shift[axis] + sizes[axis] - 1} of an array that has "
                             f"{n}")
        lo.append(first)
        shape.append(last - first)
    return tuple(lo), tuple(shape)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    window = src.params.get("window")
    if window is not None and not isinstance(window, str):
        raise ValueError(f"params.window must be the url of a level array of an OME-Zarr v2 image, got {window!r}")
    level = _Level(io, src.urls[0])
    return _WindowedArray(io, level, _Level(io, window) if window is not None else None)
