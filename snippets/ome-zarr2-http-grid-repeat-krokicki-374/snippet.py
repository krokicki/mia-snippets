"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, optionally presented on
the voxel grid of a level of another OME-Zarr v2 image whose voxels are as large or a whole number of times smaller
on each axis.

The URL is a level array's directory or its `.zarray` object (`<image>/s0/.zarray`). The group one directory up
names the array's axes and, per level, where its voxels lie: `.zattrs` `multiscales`, the level's
`coordinateTransformations` `scale` and `translation`. With `params.grid`, the url of another level array
(normally the raw a label pairs with), the array has that array's spatial shape. On each axis the array's voxel
must be k grid voxels long, k a whole number from 1: every stored voxel is then shown k times (nearest neighbour;
nothing is interpolated, mixed or dropped), a grid voxel taking the stored voxel that holds its centre, and every
grid voxel outside the array's own extent reads as `fill_value`. A label kept on a coarser, anisotropic grid than
its raw then pairs with a level of the raw shape for shape. Chunk keys are derived from `.zarray`, so a store with
no directory index (an S3 bucket over https) works; a chunk object the server answers 404 for is an unwritten
chunk and reads as `fill_value`.
"""
import json
import math
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr2-http-grid-repeat-krokicki-374"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
CACHE_BYTES = 128 << 20                          # decoded chunks kept per array (most recently used)
PLANE_CHUNKS = 64                                # access is "plane" when one stored y-x plane is at most this many
PLANE_BYTES = 256 << 20                          # chunk objects, and one presented plane at most this many bytes
WHOLE = 1e-6                                     # a scale ratio this close (relatively) to a whole number is whole
MAX_OFF = 0.25                                   # the most a placement may be off, in the array's own voxels
PAIRS = 60                                       # level pairs an error lists at most
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}

Transform = tuple[tuple[float, ...], tuple[float, ...]]     # (scale, translation) per stored axis
Geometry = tuple[float, float, str | None]                   # (scale, translation, unit) of one axis
Fit = tuple[int, int, float]                                 # (repeat, shift, off) of one axis, see _fit


class _Level:
    """`.zarray` of one level array, and what the group's `.zattrs` multiscales say about it: its axes, each
    axis's unit, and the level's scale and translation (voxel i of an axis lies at scale * i + translation)."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    "OME-Zarr v2 image (<image>/s0 or <image>/s0/.zarray), not a group and not a "
                                    f"Zarr v3 array (zarr.json){_group_offer(io, self.url)}")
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
        multiscales = attrs.get("multiscales")
        offered: list[str] = []
        for ms in multiscales if isinstance(multiscales, list) else []:
            datasets = [ds for ds in (ms.get("datasets") or [] if isinstance(ms, dict) else [])
                        if isinstance(ds, dict)]
            offered += [str(ds.get("path")) for ds in datasets]
            for ds in datasets:
                if str(ds.get("path")).strip("/") == self.path:
                    self.axes, self.units = _axes(ms.get("axes"), len(self.shape), self.group)
                    upper = ms.get("coordinateTransformations")
                    self.transform = _transform(len(self.axes), [ds.get("coordinateTransformations"), upper])
                    # every level of the image, for the errors that have to name the choices
                    self.levels: list[tuple[str, Transform | None]] = [
                        (str(d.get("path")), _transform(len(self.axes), [d.get("coordinateTransformations"), upper]))
                        for d in datasets]
                    return
        raise ValueError(f"{self.group}/.zattrs has no multiscales dataset with path {self.path!r} (it names "
                         f"{offered[:100]}): the url must be a level array directly inside an OME-Zarr v2 image group")

    def geometry(self, axis: str, transform: Transform | None = None) -> Geometry | None:
        """(scale, translation, unit) of a stored axis for this level, or for another level's `transform`: in nm
        when the axis's unit is one this snippet knows (the unit is then 'nanometer'), else in the file's own
        unit; None when the level has no usable scale."""
        transform = transform or self.transform
        if transform is None:
            return None
        i = self.axes.index(axis)
        unit = self.units[i]
        factor = NM_PER_UNIT.get(str(unit))
        if factor is None:
            return transform[0][i], transform[1][i], unit
        return transform[0][i] * factor, transform[1][i] * factor, "nanometer"

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None when a spatial axis has no scale or no known length unit."""
        found = {a: self.geometry(a) for a in self.axes if a in "zyx"}
        if any(g is None or g[2] != "nanometer" or g[0] <= 0 for g in found.values()):
            return None
        return {a: g[0] for a, g in found.items() if g is not None}

    def describe_levels(self) -> str:
        """The levels of this array's image, each with its scale and translation in storage order of the axes."""
        said = [f"{path}: scale {list(t[0])}, translation {list(t[1])}" if t else f"{path}: no scale"
                for path, t in self.levels[:100]]
        return (f"levels of {self.group} (axes {self.axes}, units {sorted({str(u) for u in self.units})}): "
                + "; ".join(said))


class _OmeZarrArray:
    def __init__(self, io: IO, meta: _Level, pins: dict[str, int], grid: _Level | None):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        self.axes = "".join(a for a in meta.axes if a not in pins)
        self.dtype = meta.stored.newbyteorder("=")
        # per stored axis: the length it is presented with, how many presented voxels show one stored voxel, and
        # the presented index at which stored voxel 0 begins: presented i shows stored (i - shift) // repeat
        self._size: list[int] = list(meta.shape)
        self._repeat: list[int] = [1] * len(meta.shape)
        self._shift: list[int] = [0] * len(meta.shape)
        self.placement: dict[str, Fit] = _placement(meta, grid) if grid is not None else {}
        for a, (repeat, shift, _) in self.placement.items():
            i = meta.axes.index(a)
            self._size[i], self._repeat[i], self._shift[i] = grid.shape[grid.axes.index(a)], repeat, shift
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(meta.axes, self._size) if a in self.axes)
        # a voxel of the presented array is a voxel of the grid
        self.voxel_size_nm: dict[str, float] | None = (grid if grid is not None else meta).voxel_nm()
        own, chunk, shown = (dict(zip(meta.axes, v)) for v in (meta.shape, meta.chunks, self._size))
        objects = -(-own["y"] // chunk["y"]) * -(-own["x"] // chunk["x"])      # under one stored y-x plane
        thick = int(np.prod([chunk[a] for a in meta.axes if a not in "yx"]))
        cheap = (objects <= PLANE_CHUNKS
                 and objects * thick * chunk["y"] * chunk["x"] * self.dtype.itemsize <= CACHE_BYTES
                 and shown["y"] * shown["x"] * self.dtype.itemsize <= PLANE_BYTES)
        self.access = "plane" if cheap else "chunk"
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array: one int or slice per axis (an axis left out is whole), an
        int drops its axis."""
        sels: list[int | slice] = [self._pins[a] if a in self._pins else region.get(a, slice(None))
                                   for a in self._m.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._size)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            block = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            block = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    block = np.take(block, np.asarray(p) - lo[i], axis=i)
        return block[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid: each one inside the stored array's extent shows stored voxel
        (i - shift) // repeat on every axis, the others are fill_value. Only the stored voxels under the box are
        read."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the part of the box that the stored array covers, in presented indices
        p_lo = [max(l, s) for l, s in zip(lo, self._shift)]
        p_hi = [min(h, s + k * n) for h, s, k, n in zip(hi, self._shift, self._repeat, m.shape)]
        if any(h <= l for l, h in zip(p_lo, p_hi)):
            return out
        inside = out[tuple(slice(l - o, h - o) for l, h, o in zip(p_lo, p_hi, lo))]
        # and the stored voxels shown there
        a_lo = [(l - s) // k for l, s, k in zip(p_lo, self._shift, self._repeat)]
        a_hi = [(h - 1 - s) // k + 1 for h, s, k in zip(p_hi, self._shift, self._repeat)]
        if all(k == 1 for k in self._repeat):
            self._stored(inside, a_lo, a_hi)
            return out
        stored = np.full([h - l for l, h in zip(a_lo, a_hi)], m.fill, self.dtype)
        self._stored(stored, a_lo, a_hi)
        shown = [(np.arange(l, h) - s) // k - a for l, h, s, k, a in zip(p_lo, p_hi, self._shift, self._repeat, a_lo)]
        inside[...] = stored[np.ix_(*shown)]
        return out

    def _stored(self, out: np.ndarray, a_lo: list[int], a_hi: list[int]) -> None:
        """Voxels [a_lo, a_hi) of the stored array (a box inside it) into `out`, which holds fill_value: a chunk
        that was never written leaves it. Only the chunks under the box are fetched."""
        m = self._m
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h in zip(cidx, m.chunks, a_lo, a_hi):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = chunk[tuple(src)]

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


def _group_offer(io: IO, url: str) -> str:
    """For the error of a url that is no array: what is there instead, as far as `.zattrs` says. The levels of the
    image group at `url`, or of the one above it (a level that does not exist); the class names of a CellMap
    annotation crop, each an image group of its own."""
    try:
        attrs = _json(io, f"{url}/.zattrs")
        above = url.rpartition("/")[0]
        if attrs is None:
            paths = _level_paths(_json(io, f"{above}/.zattrs") or {})
            return f". The image group {above} has the levels {paths}" if paths else ""
    except Exception:           # the error being written is the one to report
        return ""
    paths = _level_paths(attrs)
    if paths:
        return f". {url} is an image group; bind one of its levels: {paths} (as {url}/{paths[0]}/.zarray)"
    cellmap = attrs.get("cellmap")
    names = (cellmap.get("annotation") or {}).get("class_names") if isinstance(cellmap, dict) else None
    if isinstance(names, list) and names:
        return (f". {url} is a group without multiscales; its .zattrs names the classes "
                f"{[str(n)[:40] for n in names[:100]]}, each expected as an image group {url}/<class>")
    return f". {url} is a group without multiscales (.zattrs keys {sorted(str(k)[:40] for k in attrs)[:20]})"


def _level_paths(attrs: dict) -> list[str]:
    """The dataset paths a group's `.zattrs` multiscales name (at most 100)."""
    return [str(ds.get("path"))[:80] for ms in _dicts(attrs.get("multiscales"))
            for ds in _dicts(ms.get("datasets"))][:100]


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return STORED_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


def _transform(rank: int, lists: list[object]) -> Transform | None:
    """(scale, translation) per stored axis of a level: its own `coordinateTransformations` and then the
    multiscale's, applied in the order they are listed. None when there is no scale, or one of them is not a
    list of `rank` numbers."""
    scale, shift, found = [1.0] * rank, [0.0] * rank, False
    for listed in lists:
        for tr in _dicts(listed):
            kind = tr.get("type")
            if kind not in ("scale", "translation"):
                continue
            v = tr.get(kind)
            if (not isinstance(v, list) or len(v) != rank
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale = [a * float(b) for a, b in zip(scale, v)]
                shift = [a * float(b) for a, b in zip(shift, v)]
                found = True
            else:
                shift = [a + float(b) for a, b in zip(shift, v)]
    return (tuple(scale), tuple(shift)) if found else None


def _fit(own: Geometry | None, other: Geometry | None) -> Fit | str:
    """How one axis of an array lies on a grid, both given as (scale, translation, unit): (repeat, shift, off),
    or the reason why it does not fit.

    A coordinate names the centre of a voxel: voxel i of the array covers scale * (i - 1/2) + translation up to
    scale * (i + 1/2) + translation, and a grid voxel shows the array voxel that holds its centre. With the
    array's voxel `repeat` grid voxels long, that is array voxel (i - shift) // repeat for grid voxel i, `shift`
    being where the array's first voxel begins, counted in grid voxels from where the grid's first voxel begins
    and rounded to the nearest whole one. `off` is what the rounding moved the array by, in its own voxels
    (positive: the array really lies that much further along the axis than it is shown)."""
    if own is None or other is None or own[0] <= 0 or other[0] <= 0:
        return "a level has no scale in its multiscales"
    if own[2] != other[2]:
        return (f"it is in {own[2]!r}, the grid in {other[2]!r}; the two cannot be compared (a unit must be an "
                "NGFF length unit, or the same on both)")
    ratio = own[0] / other[0]
    repeat = round(ratio)
    if repeat < 1 or abs(ratio - repeat) > WHOLE * ratio:
        return (f"its voxel is {own[0]:g} {own[2] or ''} long, the grid's {other[0]:g}, {ratio:.6g} grid voxels: "
                "not a whole number of them")
    begins = round((own[1] - other[1]) / other[0] - (repeat - 1) / 2, 6)
    shift = math.floor(begins + 0.5)
    off = (begins - shift) / repeat
    if abs(off) > MAX_OFF:
        return (f"its first voxel begins {begins:g} grid voxels from the grid's, {abs(off):.3g} of a voxel from a "
                f"whole number, more than {MAX_OFF}: the two levels are not on one grid")
    return repeat, shift, off


def _pairs(meta: _Level, grid: _Level, spatial: list[str]) -> str:
    """Which level of `meta`'s image fits which level of `grid`'s, with the repeats per axis in storage order."""
    found: list[str] = []
    count = 0
    for path, transform in meta.levels[:100]:
        fits: list[str] = []
        for other, other_transform in grid.levels[:100]:
            if transform is None or other_transform is None:
                continue
            fit = [_fit(meta.geometry(a, transform), grid.geometry(a, other_transform)) for a in spatial]
            if not any(isinstance(f, str) for f in fit):
                fits.append(f"{other} ({'x'.join(str(f[0]) for f in fit)})")
        if fits and count < PAIRS:
            found.append(f"{path} on {', '.join(fits[:PAIRS - count])}")
            count += len(fits)
    if not found:
        return "No level of the array's image fits a level of the grid's image."
    return (f"Levels that fit, as array level on grid levels (repeats on {' x '.join(spatial)}): "
            + "; ".join(found) + ".")


def _placement(meta: _Level, grid: _Level) -> dict[str, Fit]:
    """Per spatial axis, how `meta` lies on `grid`: (repeat, shift, off) as `_fit` gives them. The two levels
    must have the same spatial axes, and on each the array's voxel must be a whole number of grid voxels long and
    begin within MAX_OFF of its own length from where a grid voxel begins; an error names the level pairs of the
    two images that fit and every level's scale and translation, so that a pair can be chosen."""
    spatial = [a for a in meta.axes if a in "zyx"]
    if sorted(spatial) != sorted(a for a in grid.axes if a in "zyx"):
        raise ValueError(f"{meta.url} has axes {meta.axes}, params.grid {grid.url} has {grid.axes}: an array is "
                         "placed on a grid with the same spatial axes")
    placed: dict[str, Fit] = {}
    for a in spatial:
        fit = _fit(meta.geometry(a), grid.geometry(a))
        if isinstance(fit, str):
            raise ValueError(f"axis {a}: {meta.url} does not lie on params.grid {grid.url}: {fit}. An array is "
                             "placed on a grid whose voxels are as large as its own or a whole number of times "
                             "smaller on every axis (each stored voxel is repeated, none is dropped or mixed): "
                             "bind a finer level of the grid's image or a coarser level of the array's. "
                             f"{_pairs(meta, grid, spatial)} {meta.describe_levels()}. {grid.describe_levels()}")
        placed[a] = fit
    outside = [a for a, (repeat, shift, _) in placed.items()
               if shift + repeat * meta.shape[meta.axes.index(a)] <= 0 or shift >= grid.shape[grid.axes.index(a)]]
    if outside:
        raise ValueError(f"{meta.url} lies wholly outside params.grid {grid.url} on {outside}: its first voxel "
                         f"begins at grid index {({a: placed[a][1] for a in spatial})} and it is "
                         f"{({a: placed[a][0] * meta.shape[meta.axes.index(a)] for a in spatial})} grid voxels "
                         f"long, the grid is {({a: grid.shape[grid.axes.index(a)] for a in spatial})}. "
                         f"{meta.describe_levels()}. {grid.describe_levels()}")
    return placed


def _index(params: dict, key: str, meta: _Level) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    if key not in meta.axes:
        raise ValueError(f"params.{key} is set but {meta.url} has no {key} axis (axes {meta.axes})")
    n = meta.shape[meta.axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {meta.url} "
                         f"({meta.axes} {meta.shape}), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one level array, got {len(src.urls)} urls")
    meta = _Level(io, src.urls[0])
    pins = {a: i for a in "tc" for i in [_index(src.params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints ({meta.axes} "
                             f"{meta.shape}); set params.t to the one to read (with a reason in the binding)")
        pins["t"] = 0
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an OME-Zarr v2 level array, got {grid!r}")
    return _OmeZarrArray(io, meta, pins, _Level(io, grid) if grid is not None else None)
