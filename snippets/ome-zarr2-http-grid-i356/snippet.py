"""One resolution level of an OME-Zarr v2 image (NGFF multiscales) at a plain HTTP(S) URL, optionally presented on
the voxel grid of another OME-Zarr v2 level.

The URL is a level array's directory or its `.zarray` object (`<image group>/s0/.zarray`). The group one directory
up names the array's axes and where its voxels lie (`.zattrs` `multiscales`: `axes`, and the level's
`coordinateTransformations`, a `scale` and a `translation`). With `params.grid`, the url of another level array,
the array has that array's shape on z, y and x: its voxel 0 sits at index (translation - grid translation) / scale,
read from both groups, and whatever lies outside its own extent is `fill_value`. A label that is a few planes
shorter than its raw then pairs with it, and the two groups' transformations are checked instead of assumed.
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

STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
SPATIAL = "zyx"
CACHE_BYTES = 256 << 20                          # decoded chunks kept per array (most recently used)
WHOLE = 1e-4                                     # a shift this close to a whole number of voxels is whole
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
Transform = tuple[list[float], list[float]]      # index -> world per stored axis: index * scale + translation


class _Meta:
    """`.zarray` of one level array, and its axes, units and transformation from the group's `.zattrs`."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): the url must be a level array of an "
                                    "OME-Zarr v2 image (<image group>/s0 or <image group>/s0/.zarray), not the "
                                    "group and not a Zarr v3 array (zarr.json)")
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
        self.axes, self.units, self.levels = _multiscale(io, self.group, self.path, len(self.shape))
        self.transform: Transform | None = self.levels[self.path]

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None without a scale or a length unit this snippet knows."""
        if self.transform is None:
            return None
        voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0)
                 for a, s, u in zip(self.axes, self.transform[0], self.units) if a in SPATIAL}
        return voxel if all(v > 0 for v in voxel.values()) else None

    def offers(self) -> str:
        """Every level of the array's image group with its scale and translation, for an error to list."""
        return "; ".join(f"{path}: " + ("no readable scale" if tr is None else f"scale {tr[0]} translation {tr[1]}")
                         for path, tr in self.levels.items())


class _GridArray:
    def __init__(self, io: IO, meta: _Meta, pins: dict[str, int], shift: dict[str, int], size: dict[str, int]):
        self._io, self._m = io, meta
        self._pins = pins                           # stored axis -> its one index
        self._shift = [shift.get(a, 0) for a in meta.axes]      # index of stored voxel 0 on the presented grid
        self._size = [size[a] for a in meta.axes]               # presented length of each stored axis
        self.axes = "".join(a for a in meta.axes if a not in pins)
        self.shape: tuple[int, ...] = tuple(size[a] for a in self.axes)
        self.dtype = meta.stored.newbyteorder("=")
        own, chunk = dict(zip(meta.axes, meta.shape)), dict(zip(meta.axes, meta.chunks))
        self.access = "plane" if all(chunk[a] >= own[a] for a in "yx") else "chunk"
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm()
        self._missing: set[str] = set()             # chunk keys the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array, one int or slice per axis; an int drops its axis."""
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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array, and every chunk that was
        never written, is fill_value."""
        m = self._m
        out = np.full([h - l for l, h in zip(lo, hi)], m.fill, self.dtype)
        # the same box in the stored array's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, m.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            chunk = self._chunk(cidx)
            if chunk is None:
                continue
            src, dst = [], []
            for k, c, l, h, s, o in zip(cidx, m.chunks, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, (k + 1) * c)        # in the stored array's index
                src.append(slice(start - k * c, stop - k * c))
                dst.append(slice(start + s - o, stop + s - o))
            out[tuple(dst)] = chunk[tuple(src)]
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


def _multiscale(io: IO, group: str, path: str, rank: int) -> tuple[str, list[str | None],
                                                                   dict[str, Transform | None]]:
    """(axes, each axis's unit, every level's transformation by its path) from the `multiscales` of the image
    group: the entry whose `datasets` name the level array's directory `path`."""
    attrs = _json(io, f"{group}/.zattrs") or {}
    multiscales = attrs.get("multiscales")
    offered: list[str] = []
    for ms in multiscales if isinstance(multiscales, list) else []:
        datasets = [ds for ds in (ms.get("datasets") or [] if isinstance(ms, dict) else []) if isinstance(ds, dict)]
        names = [str(ds.get("path")).strip("/") for ds in datasets]
        offered += names
        if path in names:
            axes, units = _axes(ms.get("axes"), rank, group)
            levels = {n: _transform(rank, [ds.get("coordinateTransformations"), ms.get("coordinateTransformations")])
                      for n, ds in zip(names, datasets)}
            return axes, units, levels
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r} (its multiscales name "
                     f"{offered or 'no dataset'}): the url must be a level array directly inside an OME-Zarr v2 "
                     "image group")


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


def _transform(rank: int, transforms: list[object]) -> Transform | None:
    """index -> world of one level, per stored axis: its dataset's `coordinateTransformations` applied in the order
    listed, then the multiscale's own. None when there is no scale, or an entry is not a `scale` or a `translation`
    with one number per axis (`identity` changes nothing)."""
    scale, shift, found = [1.0] * rank, [0.0] * rank, False
    for listed in transforms:
        if listed is None:
            continue
        if not isinstance(listed, list):
            return None
        for tr in listed:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "identity":
                continue
            v = tr.get(kind) if kind in ("scale", "translation") else None
            if (not isinstance(v, list) or len(v) != rank
                    or not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
                return None
            if kind == "scale":
                scale, shift, found = [a * b for a, b in zip(scale, v)], [a * b for a, b in zip(shift, v)], True
            else:
                shift = [a + b for a, b in zip(shift, v)]
    return (scale, shift) if found else None


def _placement(meta: _Meta, grid: _Meta) -> dict[str, int]:
    """Index on `grid` of `meta`'s voxel 0 per spatial axis: (translation - grid translation) / scale, with equal
    scales and a whole number of voxels required."""
    spatial = [a for a in meta.axes if a in SPATIAL]
    if set(spatial) != {a for a in grid.axes if a in SPATIAL}:
        raise ValueError(f"{meta.url} has axes {meta.axes}, params.grid {grid.url} has {grid.axes}: an array is "
                         "placed on a grid with the same spatial axes")
    for m in (meta, grid):
        if m.transform is None or min(m.transform[0][m.axes.index(a)] for a in spatial) <= 0:
            raise ValueError(f"params.grid needs a positive scale (and at most a translation) in the multiscales "
                             f"coordinateTransformations of both levels; {m.group}/.zattrs gives {m.offers()}")
    assert meta.transform is not None and grid.transform is not None
    shift: dict[str, int] = {}
    for a in spatial:
        i, j = meta.axes.index(a), grid.axes.index(a)
        unit, g_unit = meta.units[i], grid.units[j]
        if unit == g_unit:
            f = g = 1.0                         # the same unit, or none on both: compared as written
        elif str(unit) in NM_PER_UNIT and str(g_unit) in NM_PER_UNIT:
            f, g = NM_PER_UNIT[str(unit)], NM_PER_UNIT[str(g_unit)]
        else:
            raise ValueError(f"{meta.url} axis {a} has unit {unit!r}, params.grid {grid.url} has {g_unit!r}: "
                             "they cannot be compared")
        scale, g_scale = meta.transform[0][i] * f, grid.transform[0][j] * g
        if abs(scale - g_scale) > 1e-6 * max(scale, g_scale):
            raise ValueError(f"{meta.url} has scale {meta.transform[0]} on {meta.axes}, params.grid {grid.url} has "
                             f"{grid.transform[0]} on {grid.axes}; an array is only placed on a grid of its own "
                             f"voxel size. The levels of {grid.group}: {grid.offers()}. The levels of {meta.group}: "
                             f"{meta.offers()}")
        s = (meta.transform[1][i] * f - grid.transform[1][j] * g) / scale
        if abs(s - round(s)) > WHOLE:
            raise ValueError(f"{meta.url} translation {meta.transform[1]} on {meta.axes} is not a whole number of "
                             f"voxels from params.grid {grid.url} translation {grid.transform[1]} on {grid.axes} at "
                             f"scale {meta.transform[0]} (axis {a}: {s:g} voxels)")
        shift[a] = int(round(s))
        n, g_n = meta.shape[i], grid.shape[j]
        if shift[a] >= g_n or shift[a] + n <= 0:
            raise ValueError(f"{meta.url} lies outside params.grid {grid.url} on axis {a}: its {n} voxels start at "
                             f"grid index {shift[a]}, the grid has {g_n}")
    return shift


def _index(params: dict, key: str, meta: _Meta) -> int | None:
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
        raise ValueError(f"ome-zarr2-http-grid-i356 reads one level array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0])
    pins = {a: i for a in "tc" for i in [_index(src.params, a, meta)] if i is not None}
    if "t" in meta.axes and "t" not in pins:
        if meta.shape[meta.axes.index("t")] != 1:
            raise ValueError(f"{meta.url} has {meta.shape[meta.axes.index('t')]} timepoints ({meta.axes} "
                             f"{meta.shape}); set params.t to the one to read (with a reason in the binding)")
        pins["t"] = 0
    size, shift = dict(zip(meta.axes, meta.shape)), {}
    grid_url = src.params.get("grid")
    if grid_url is not None:
        if not isinstance(grid_url, str) or not grid_url:
            raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid_url!r}")
        grid = _Meta(io, grid_url)
        shift = _placement(meta, grid)
        size.update({a: grid.shape[grid.axes.index(a)] for a in shift})
    return _GridArray(io, meta, pins, shift, size)
