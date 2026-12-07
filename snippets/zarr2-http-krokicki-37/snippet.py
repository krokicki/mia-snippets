"""One Zarr v2 array at a plain HTTP(S) URL, read chunk by chunk without a directory listing.

The URL is the array's directory or its `.zarray` object. Chunk keys are derived from `.zarray` (shape, chunks,
dimension_separator), so a store with no directory index (an S3 bucket over https) works; a chunk object the
server answers 404 for is an unwritten chunk and reads as `fill_value`.

`.zattrs` `resolution` (or `voxel_size`) and `offset` are the funlib / daisy / gunpowder attributes: world units
(nm), one number per *spatial* dimension. An array with channels has fewer numbers than dimensions (18 x 300 x
650 x 650 with resolution [400, 168, 168]); they belong to the dimensions `axis_names` does not mark as channels
with a trailing `^`, or to the last ones. With `params.grid` the array is presented on another array's voxel grid,
at the index the two offsets put it, compared over the spatial axes only: a zyx label that is an offset crop of
its czyx raw then has the raw's zyx shape.
"""
import itertools
import json
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # by array rank, unless params.axes says otherwise
SPATIAL = "zyx"
NANOMETRE = {"nm", "nanometer", "nanometers", "nanometre", "nanometres"}
CACHE_BYTES = 1 << 30                            # decoded chunks kept, over all arrays this module has open
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "zlib": zlib.decompress,
    "gzip": lambda b: zlib.decompress(b, 31),
    "blosc": imagecodecs.blosc_decode,
    "zstd": imagecodecs.zstd_decode,
}

_serial = itertools.count()                          # one number per opened array: its keys in _cache
_cache: dict[tuple[int, str], np.ndarray] = {}       # decoded chunks of every open array, least recently used first


class _Meta:
    """`.zarray` and `.zattrs` of one array directory."""

    def __init__(self, io: IO, url: str, what: str = "the url"):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            raise FileNotFoundError(f"{self.url}/.zarray not found (HTTP 404): {what} must be a Zarr v2 array "
                                    "directory or its .zarray, not a group and not a Zarr v3 array (zarr.json)")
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
        attrs = _json(io, f"{self.url}/.zattrs") or {}
        # what the file says about its grid, as found: quoted in every error about it
        self.attrs = {k: attrs[k] for k in ("axis_names", "resolution", "voxel_size", "offset", "units") if k in attrs}
        rank, names = len(self.shape), attrs.get("axis_names")
        res, vox = _per_dim(attrs.get("resolution"), rank, names), _per_dim(attrs.get("voxel_size"), rank, names)
        # the two names of one thing (daisy wrote `resolution`, funlib.persistence writes `voxel_size`); a file whose
        # two disagree says nothing this reader can rely on
        self.resolution = None if res is not None and vox is not None and res != vox else res or vox
        self.offset = _per_dim(attrs.get("offset"), rank, names)
        units = attrs.get("units")
        self.nanometres = not isinstance(units, list) or all(
            u is None or (isinstance(u, str) and (u.strip() == "" or u.strip().lower() in NANOMETRE)) for u in units)

    def on(self, axes: str, values: tuple[float | None, ...] | None) -> dict[str, float]:
        """`values` (one per dimension, None where the file gives none) by spatial axis letter."""
        return {a: v for a, v in zip(axes, values or ()) if a in SPATIAL and v is not None}

    def says(self) -> str:
        return f"{self.url} (shape {list(self.shape)}, .zattrs {json.dumps(self.attrs)})"


class _ZarrArray:
    def __init__(self, io: IO, meta: _Meta, axes: str, grid: tuple[_Meta, str] | None):
        self._io, self._m = io, meta
        self._id = next(_serial)
        self.axes = axes
        self.dtype = meta.stored.newbyteorder("=")
        self.access = "chunk"
        self._shift = (0,) * len(meta.shape)        # index of this array's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = meta.shape
        if grid is not None:
            self._shift, self.shape = _placement(meta, axes, *grid)
        res = meta.on(axes, meta.resolution)
        spatial = [a for a in axes if a in SPATIAL]
        known = meta.nanometres and all(res.get(a, 0) > 0 for a in spatial)
        self.voxel_size_nm: dict[str, float] | None = {a: res[a] for a in spatial} if known else None
        self._missing: set[str] = set()             # chunk keys the server answered 404 for

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored array is fill_value."""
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
        if (self._id, key) in _cache:
            _cache[self._id, key] = _cache.pop((self._id, key))     # most recently used last
            return _cache[self._id, key]
        data = _body(self._io, f"{m.url}/{key}")
        if data is None:
            self._missing.add(key)
            return None
        if m.decode is not None:
            data = m.decode(data)
        size = int(np.prod(m.chunks)) * m.stored.itemsize
        if len(data) != size:
            raise ValueError(f"{m.url}/{key}: {len(data)} bytes decoded, a {m.stored} chunk of {m.chunks} holds {size}")
        chunk = np.frombuffer(data, m.stored).reshape(m.chunks, order=m.order).astype(self.dtype, copy=False)
        _cache[self._id, key] = chunk
        while len(_cache) > 1 and sum(c.nbytes for c in _cache.values()) > CACHE_BYTES:
            del _cache[next(iter(_cache))]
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


def _per_dim(value: object, rank: int, axis_names: object) -> tuple[float | None, ...] | None:
    """A `.zattrs` list of numbers as one entry per array dimension, None for a dimension it does not cover.

    One number per dimension is taken as it stands. Fewer are the spatial dimensions' (funlib.persistence): the
    dimensions `axis_names` does not mark as channels with a trailing `^` when there are exactly that many,
    otherwise the last ones. Anything else is None: the file does not say.
    """
    if not isinstance(value, list) or not 0 < len(value) <= rank:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    dims = list(range(rank - len(value), rank))
    if isinstance(axis_names, list) and len(axis_names) == rank and all(isinstance(n, str) for n in axis_names):
        unmarked = [i for i, n in enumerate(axis_names) if not n.endswith("^")]
        if len(unmarked) == len(value):
            dims = unmarked
    out: list[float | None] = [None] * rank
    for i, v in zip(dims, value):
        out[i] = float(v)
    return tuple(out)


def _axes(value: object, meta: _Meta, param: str) -> str:
    """One czyx letter per dimension of `meta`: `value` (params.axes or params.grid_axes), or the default by rank."""
    rank = len(meta.shape)
    offers = (f"one letter of 'czyx' per dimension in storage order, each at most once, with y and x; "
              f"{meta.says()} has {rank} dimensions" + (f", by default {DEFAULT_AXES[rank]!r}" if rank in DEFAULT_AXES else ""))
    if value is None:
        if rank not in DEFAULT_AXES:
            raise ValueError(f"params.{param} is needed: {offers}")
        return DEFAULT_AXES[rank]
    if not (isinstance(value, str) and len(value) == rank and len(set(value)) == rank
            and set(value) <= set("czyx") and {"y", "x"} <= set(value)):
        raise ValueError(f"params.{param} {value!r} does not fit: {offers}")
    return value


def _placement(meta: _Meta, axes: str, grid: _Meta, grid_axes: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(shift, shape) of `meta` presented on `grid`: per dimension, the index on the grid of its voxel 0 and the
    presented size. A spatial axis takes the grid's size and the shift (offset - grid offset) / resolution, which
    must be whole voxels; a channel axis keeps its own size, and the grid's channel axis plays no part."""
    spatial = "".join(a for a in SPATIAL if a in axes)
    if spatial != "".join(a for a in SPATIAL if a in grid_axes):
        raise ValueError(f"{meta.says()} has the spatial axes {spatial!r} of {axes!r}, params.grid {grid.says()} "
                         f"has those of {grid_axes!r}; an array is placed on a grid with the same spatial axes "
                         "(params.axes and params.grid_axes name them)")
    found = {}
    for m, ax in ((meta, axes), (grid, grid_axes)):
        res, off = m.on(ax, m.resolution), m.on(ax, m.offset)
        if set(res) != set(spatial) or set(off) != set(spatial) or min(res.values()) <= 0:
            raise ValueError(f"params.grid needs .zattrs 'offset' and 'resolution' (or 'voxel_size', the same "
                             f"numbers if both are there) with one number per spatial dimension on both arrays; "
                             f"{m.says()} read as {ax!r} gives resolution {res}, offset {off}")
        found[m] = res, off
    (res, off), (gres, goff) = found[meta], found[grid]
    if res != gres:
        raise ValueError(f"{meta.says()} has resolution {res}, params.grid {grid.says()} has {gres}; an array is "
                         "only placed on a grid of its own voxel size")
    size = dict(zip(grid_axes, grid.shape))
    shift, shape = [], []
    for a, n in zip(axes, meta.shape):
        if a not in SPATIAL:
            shift.append(0)
            shape.append(n)
            continue
        s = (off[a] - goff[a]) / res[a]
        if abs(s - round(s)) > 1e-6:
            raise ValueError(f"{meta.says()} is not a whole number of voxels from params.grid {grid.says()} on "
                             f"{a}: ({off[a]} - {goff[a]}) / {res[a]} = {s}")
        s = int(round(s))
        if s >= size[a] or s + n <= 0:
            raise ValueError(f"{meta.says()} lies outside params.grid {grid.says()} on {a}: its {n} voxels start "
                             f"at index {s} of {size[a]}")
        shift.append(s)
        shape.append(size[a])
    return tuple(shift), tuple(shape)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"zarr2-http-krokicki-37 reads one array, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0])
    axes = _axes(src.params.get("axes"), meta, "axes")
    url = src.params.get("grid")
    if url is None:
        if src.params.get("grid_axes") is not None:
            raise ValueError("params.grid_axes names the axes of params.grid, which is not set")
        return _ZarrArray(io, meta, axes, None)
    if not isinstance(url, str):
        raise ValueError(f"params.grid must be the url of a Zarr v2 array, got {url!r}")
    grid = _Meta(io, url, "params.grid")
    return _ZarrArray(io, meta, axes, (grid, _axes(src.params.get("grid_axes"), grid, "grid_axes")))
