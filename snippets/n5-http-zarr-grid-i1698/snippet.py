"""One N5 dataset (one scale level of a group) at a plain HTTP(S) URL, optionally presented on the voxel grid of a
level array of an OME-Zarr v2 image whose voxel size is a whole fraction or a whole multiple of its own on each
axis.

The URL is the dataset's directory or its `attributes.json` object. Everything about the stored array comes from
that document: `dimensions`, `blockSize`, `dataType` and `compression`, all in N5's order (x first). Block objects
are named `<dataset>/<i0>/<i1>/.../<in>` by grid position in that order, so a store with no directory index (an S3
bucket over https) works; a block the server answers 404 for was never written and reads as 0. A block is its N5
header (mode, rank, the block's own size) followed by the compressed voxels, big-endian with the first dimension
fastest. The array is presented with the dimensions reversed (x, y, z stored is `zyx`).

With `params.grid`, the url of a level array of an OME-Zarr v2 image (normally the raw level a label pairs with),
the array is presented with that array's spatial shape and voxel size. The N5 dataset is placed by its `transform`
(`scale` and `translate`, the centre of its voxel 0), the grid by its image's NGFF `multiscales` (the level's
`scale` and `translation`, followed by the multiscale's own). Each grid voxel is read from the one stored voxel
that holds its centre, so a stored value is repeated or left out and never mixed with another:

- where the dataset's voxel is k grid voxels long (k = 1, 2, 3, ...), each stored voxel fills k grid voxels;
- where the grid's voxel is k stored voxels long (k = 2, 3, ...), one stored voxel in k is read.

The two grids' voxel edges must coincide to within `params.residual` of a voxel of the finer of the two (0.001
when it is not given). Outside the dataset's own extent the grid reads 0, at no request. `params.translate`
replaces the dataset's stated `translate` on the axes it names, for a file whose own is known to be wrong.

Decoded blocks are kept, most recently used last, up to CACHE_BYTES per array. A read takes its blocks in batches;
nothing is dropped from the cache while a batch is being collected, and the batch keeps its own references until
it is pasted, so no block a read still needs is lost to the bound. The bound is restored after each batch, and
so holds between reads.
"""
import bz2
import json
import lzma
import math
import struct
import zlib
from itertools import product
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-zarr-grid-i1698"
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # by rank, the reverse of N5's x, y[, z[, c]]
SPATIAL = "zyx"
GRID_AXES = "tczyx"                              # the axis names an OME-Zarr image may have
CACHE_BYTES = 128 << 20                          # decoded blocks kept per array between batches (most recently used)
BATCH = 64                                       # blocks asked for in one io.read_many, at most; fewer where
#                                                  that many decoded would pass CACHE_BYTES (always one)
LISTED = 16                                      # levels an error message lists (and looks for) at most
SCALE_TOLERANCE = 1e-6                           # relative difference up to which a voxel size ratio is whole
RESIDUAL = 1e-3                                  # finer voxels two grids' edges may lie apart without params.residual
RESIDUAL_MAX = 0.49                              # the most params.residual may accept: at half a voxel a grid
#                                                  voxel's centre lies on the edge between two stored voxels
ON_EDGE = 1e-6                                   # a residual under this is none: the centre of an even reduction
#                                                  then lies on a stored voxel's edge and the upper voxel is read
NM = {"nm": 1.0, "nanometer": 1.0, "nanometre": 1.0,
      "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "micrometer": 1e3, "micrometre": 1e3,
      "mm": 1e6, "millimeter": 1e6, "millimetre": 1e6,
      "angstrom": 0.1, "å": 0.1}                 # nm per unit, for N5 `units` and NGFF axis units alike


def _inflate(data: bytes, limit: int) -> bytes:
    return zlib.decompressobj(47).decompress(data, limit)      # 47: gzip or zlib, told by the stream's header


# compression type -> (stored bytes, the most bytes a block can hold + 1) -> the block's voxels
DECODERS: dict[str, Callable[[bytes, int], bytes]] = {
    "raw": lambda b, n: b,
    "gzip": _inflate,
    "bzip2": lambda b, n: bz2.BZ2Decompressor().decompress(b, n),
    "xz": lambda b, n: lzma.LZMADecompressor().decompress(b, n),
    "zstd": lambda b, n: bytes(imagecodecs.zstd_decode(b)),
    "zstandard": lambda b, n: bytes(imagecodecs.zstd_decode(b)),
    "blosc": lambda b, n: bytes(imagecodecs.blosc_decode(b)),
}


class _Dataset:
    """The `attributes.json` of one N5 dataset, with every per-dimension list reversed into the presented order.
    `scale` and `origin` (the centre of voxel 0) are in nm per spatial axis, each None when the file does not
    state it with a unit."""

    def __init__(self, io: IO, url: str):
        self.url = _dataset_url(url)
        attrs = _json(io, f"{self.url}/attributes.json")
        if attrs is None:
            raise FileNotFoundError(f"{self.url}/attributes.json not found (HTTP 404): the url must be an N5 "
                                    f"dataset's directory or its attributes.json; {_offers(io, self.url, None)}")
        if "dimensions" not in attrs:
            raise ValueError(f"{self.url}/attributes.json has no 'dimensions' (keys {sorted(attrs)}): it is an N5 "
                             f"group, and this snippet reads one dataset of it; {_offers(io, self.url, attrs)}")
        self.shape = _sizes(self.url, "dimensions", attrs["dimensions"])
        self.block = _sizes(self.url, "blockSize", attrs.get("blockSize"))
        if len(self.block) != len(self.shape):
            raise ValueError(f"{self.url}: dimensions {attrs['dimensions']} with blockSize {attrs['blockSize']}")
        if attrs.get("dataType") not in DTYPES:
            raise ValueError(f"{self.url}: dataType {attrs.get('dataType')!r} is not one of {list(DTYPES)}")
        self.dtype = np.dtype(attrs["dataType"])
        compression = attrs.get("compression")
        kind = compression.get("type") if isinstance(compression, dict) else attrs.get("compressionType")
        if kind not in DECODERS:
            raise ValueError(f"{self.url}: compression {compression!r} is not one of {sorted(DECODERS)}")
        self.decode = DECODERS[kind]
        if len(self.shape) not in DEFAULT_AXES:
            raise ValueError(f"{self.url} has {len(self.shape)} dimensions {attrs['dimensions']}; this snippet "
                             "reads 2 (x, y), 3 (x, y, z) or 4 (x, y, z, channel)")
        self.axes: str = DEFAULT_AXES[len(self.shape)]
        self.scale, self.origin = _geometry(self.url, attrs, self.axes)

    def spatial(self) -> dict[str, int]:
        return {a: n for a, n in zip(self.axes, self.shape) if a in SPATIAL}

    def text(self, origin: dict[str, float] | None = None) -> str:
        """What the dataset states (or, with `origin`, is placed by), for an error message."""
        origin = self.origin if origin is None else origin
        return (f"voxel size {_fmt(self.scale) if self.scale else 'not stated'}, translate "
                f"{_fmt(origin) if origin else 'not stated'} (nm)")


class _Level:
    """What an OME-Zarr multiscale says about one of its datasets, in nm per spatial axis: the voxel size
    (`scale`) and the centre of voxel 0 (`origin`), each None when the transformations or units do not give it."""

    def __init__(self, path: str, scale: dict[str, float] | None, origin: dict[str, float] | None, found: str):
        self.path, self.scale, self.origin = path, scale, origin
        self.found = found                          # the transformations and units as written, for an error message

    def text(self) -> str:
        if self.scale is None:
            return f"no scale in a length unit this snippet can read ({self.found})"
        where = _fmt(self.origin) if self.origin is not None else f"not readable here ({self.found})"
        return f"voxel size {_fmt(self.scale)}, translation {where} (nm)"


class _Grid:
    """The level array of an OME-Zarr v2 image that gives the presented grid: its shape from `.zarray`, its axes,
    voxel size and position from the `multiscales` of the `.zattrs` of the group one directory up. None of its
    chunks is read."""

    def __init__(self, io: IO, url: str):
        self.url = _array_url(url)
        meta = _json(io, f"{self.url}/.zarray")
        if meta is None:
            inside = _level_paths(_json(io, f"{self.url}/.zattrs") or {})
            raise FileNotFoundError(
                f"{self.url}/.zarray not found (HTTP 404): params.grid must be a level array of an OME-Zarr v2 "
                "image (<image>/s0 or <image>/s0/.zarray), not the group, not a Zarr v3 array (zarr.json) and not "
                "an N5 dataset" + (f"; {self.url} is an image group, its level arrays are {inside}" if inside else ""))
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{self.url}: zarr_format {meta.get('zarr_format')!r}, params.grid is a Zarr v2 array")
        shape = meta.get("shape")
        if not isinstance(shape, list) or not shape or \
                not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape):
            raise ValueError(f"{self.url}/.zarray: shape {shape!r} is not a list of positive integers")
        self.shape: tuple[int, ...] = tuple(shape)
        group, _, path = self.url.rpartition("/")
        attrs = _json(io, f"{group}/.zattrs") or {}
        self.axes, self.level, self.levels = _multiscale(attrs, group, path, len(self.shape))

    def spatial(self) -> dict[str, int]:
        return {a: n for a, n in zip(self.axes, self.shape) if a in SPATIAL}


class _Fit:
    """How the dataset's voxels lie on the grid along one spatial axis. `repeated`: one stored voxel is `factor`
    grid voxels long (1: the same size) and stored voxel 0 starts at grid index `first`. Otherwise one grid voxel
    is `factor` stored voxels long (2 or more), grid voxel 0 starts at stored index `first` and holds its centre
    in the stored voxel `pick` further on. `residual`: how far the voxel edges of the two lie apart, in voxels of
    the finer of the two, from -0.5 up to 0.5; `off`: the same as dataset edge minus grid edge, in nm."""

    def __init__(self, repeated: bool, factor: int, first: int, pick: int, residual: float, off: float):
        self.repeated, self.factor, self.first, self.pick = repeated, factor, first, pick
        self.residual, self.off = residual, off

    def index(self, grid: np.ndarray) -> np.ndarray:
        """The stored index that holds the centre of each grid voxel (int64); it may lie outside the dataset."""
        if self.repeated:
            return (grid - self.first) // self.factor
        return grid * self.factor + (self.first + self.pick)

    def span(self, n: int) -> tuple[int, int]:
        """The grid indices [lo, hi) that are read from a dataset of `n` voxels."""
        if self.repeated:
            return self.first, self.first + self.factor * n
        at = self.first + self.pick
        return math.ceil(-at / self.factor), math.floor((n - 1 - at) / self.factor) + 1

    def text(self) -> str:
        return f"*{self.factor}" if self.repeated else f"/{self.factor}"


class _N5Array:
    def __init__(self, io: IO, ds: _Dataset, fits: dict[str, _Fit] | None, onto: _Grid | None):
        self._io, self._d = io, ds
        # per stored axis: how it lies on the presented grid (None: as stored), and the presented length
        self._fits = [(fits or {}).get(a) for a in ds.axes]
        extent = onto.spatial() if onto is not None else {}
        self.axes: str = ds.axes
        self.shape: tuple[int, ...] = tuple(extent.get(a, n) for a, n in zip(ds.axes, ds.shape))
        self.dtype = ds.dtype
        self.access = "chunk"                       # a read costs the blocks that hold the box's voxels
        voxel = onto.level.scale if onto is not None else ds.scale     # a placed array has the voxels of its grid
        self.voxel_size_nm: dict[str, float] | None = {a: voxel[a] for a in ds.axes if a in SPATIAL} \
            if voxel else None
        self._missing: set[str] = set()             # block names the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels: list[int | slice] = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        out = np.zeros([len(p) for p in picks], self.dtype)
        if out.size:
            self._paste(out, picks)
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _paste(self, out: np.ndarray, picks: list[range]) -> None:
        """Writes into `out`, which holds 0, the stored voxel of every presented index in `picks` that is read
        from inside the dataset. Only the blocks that hold one of those voxels are fetched, and a block that was
        never written leaves 0."""
        d = self._d
        runs: list[dict[int, tuple[slice, slice | np.ndarray]]] = []   # per axis, block index -> (in out, in block)
        for p, fit, n, b in zip(picks, self._fits, d.shape, d.block):
            index = np.arange(p.start, p.stop, p.step, dtype=np.int64)
            if fit is not None:
                index = fit.index(index)
            inside = np.flatnonzero((index >= 0) & (index < n))     # one run: index rises or falls with position
            if len(inside) == 0:
                return
            index = index[inside]
            cuts = [0, *(np.flatnonzero(np.diff(index // b)) + 1).tolist(), len(index)]
            runs.append({int(index[i] // b): (slice(int(inside[i]), int(inside[j - 1]) + 1),
                                              _selection(index[i:j] - (index[i] // b) * b))
                         for i, j in zip(cuts, cuts[1:])})
        wanted = list(product(*runs))
        # a batch's blocks are all held until it is pasted: no more of them than the cache may keep, and one at least
        size = max(1, min(BATCH, CACHE_BYTES // (math.prod(d.block) * d.dtype.itemsize)))
        for start in range(0, len(wanted), size):
            batch = wanted[start:start + size]
            for grid, block in zip(batch, self._blocks(batch)):
                if block is None:
                    continue
                for axis, (k, by_block) in enumerate(zip(grid, runs)):
                    block = block[(slice(None),) * axis + (by_block[k][1],)]
                out[tuple(by_block[k][0] for k, by_block in zip(grid, runs))] = block

    def _blocks(self, grids: list[tuple[int, ...]]) -> list[np.ndarray | None]:
        """The decoded blocks at these grid positions (presented order), None for one that was never written.
        Those not held are fetched together where the harness can (`io.read_many`), else one at a time.

        Nothing leaves the cache while the batch is collected: the bound is restored once every block of the
        batch is in the list returned, which keeps them for the caller whatever the cache then drops."""
        d = self._d
        names = ["/".join(str(k) for k in reversed(grid)) for grid in grids]   # N5 names a block x first
        absent = [name for name in dict.fromkeys(names) if name not in self._cache and name not in self._missing]
        bodies = dict(zip(absent, _bodies(self._io, [f"{d.url}/{name}" for name in absent])))
        found = [self._block(grid, name, bodies) for grid, name in zip(grids, names)]
        self._trim()
        return found

    def _block(self, grid: tuple[int, ...], name: str, bodies: dict[str, bytes | None]) -> np.ndarray | None:
        """The decoded block `name` at `grid`, None for one that was never written, as the most recently used of
        the cache. One that is not held is decoded from its object in `bodies`; one that is neither held nor
        there (it was dropped since it was last looked for) is read again, never taken for held."""
        if name in self._missing:
            return None
        block = self._cache.pop(name, None)
        if block is None:
            url = f"{self._d.url}/{name}"
            data = bodies[name] if name in bodies else _body(self._io, url)
            if data is None:
                self._missing.add(name)
                return None
            block = _decode(data, self._d, grid, url)
        self._cache[name] = block                           # most recently used last
        return block

    def _trim(self) -> None:
        """Drops the least recently used blocks until those kept are within CACHE_BYTES. The most recent one
        stays even when it alone is larger, so that the planes of one block are not each a decode."""
        held = sum(block.nbytes for block in self._cache.values())
        while len(self._cache) > 1 and held > CACHE_BYTES:
            held -= self._cache.pop(next(iter(self._cache))).nbytes


def _decode(data: bytes, d: _Dataset, grid: tuple[int, ...], url: str) -> np.ndarray:
    """A block object as an array in the presented order: its header, then the voxels through the compression.
    The block has the size its own header gives: an edge block may be cut at the dataset's end or padded to
    blockSize, and it must hold every voxel the dataset has at its grid position."""
    rank = len(d.block)
    if len(data) < 4:
        raise ValueError(f"{url}: {len(data)} bytes, shorter than an N5 block header")
    mode, ndim = struct.unpack(">HH", data[:4])
    if mode not in (0, 1) or ndim != rank or len(data) < 4 + 4 * ndim + 4 * mode:
        raise ValueError(f"{url}: N5 block header with mode {mode} and {ndim} dimensions in {len(data)} bytes; "
                         f"this snippet reads modes 0 and 1 of a dataset of {rank} dimensions")
    size = struct.unpack(f">{ndim}I", data[4:4 + 4 * ndim])
    held = tuple(reversed(size))
    needed = [min(b, n - k * b) for k, b, n in zip(grid, d.block, d.shape)]
    if any(h > b or h < n for h, b, n in zip(held, d.block, needed)):
        raise ValueError(f"{url}: its header gives a block of {list(size)}; the dataset's blockSize is "
                         f"{list(reversed(d.block))} and it has {list(reversed(needed))} voxels there")
    count = math.prod(held)
    start = 4 + 4 * ndim
    if mode == 1:       # varlength mode: the number of elements is stated; only a full block is voxels
        stated = struct.unpack(">I", data[start:start + 4])[0]
        start += 4
        if stated != count:
            raise ValueError(f"{url}: a varlength block of {stated} elements in a block of {list(size)}")
    try:
        voxels = d.decode(data[start:], count * d.dtype.itemsize + 1)
    except Exception as e:      # zlib.error, OSError, LZMAError and imagecodecs' errors share no base class
        raise ValueError(f"{url}: its {len(data) - start} stored bytes do not decode: {type(e).__name__}: {e}")
    if len(voxels) != count * d.dtype.itemsize:
        raise ValueError(f"{url}: {len(voxels)} bytes decoded, a {d.dtype} block of {list(size)} holds "
                         f"{count * d.dtype.itemsize}")
    return np.frombuffer(voxels, d.dtype.newbyteorder(">")).reshape(held).astype(d.dtype)


def _selection(index: np.ndarray) -> slice | np.ndarray:
    """`index` (positions along one axis of a block, at least one) as a slice when they are evenly spaced and
    rising, so that taking them copies nothing; otherwise as they are (a voxel repeated, or a falling order)."""
    step = int(index[1] - index[0]) if len(index) > 1 else 1
    if step > 0 and bool(np.all(np.diff(index) == step)):
        return slice(int(index[0]), int(index[-1]) + 1, step)
    return index


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its attributes.json url."""
    url = url.rstrip("/")
    return url[:-len("/attributes.json")] if url.endswith("/attributes.json") else url


def _array_url(url: str) -> str:
    """The Zarr array directory's url without a trailing slash, from the directory url or its `.zarray` url."""
    url = url.rstrip("/")
    return url[:-len("/.zarray")] if url.endswith("/.zarray") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in an N5 or Zarr store: this key was never written)."""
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


def _bodies(io: IO, urls: list[str]) -> list[bytes | None]:
    """Each object whole, in order, None for one the server says is not there: together where the harness can
    (`io.read_many`); one at a time on a harness pinned before it, and where an object has to be staged whole."""
    many = getattr(io, "read_many", None)
    if many is not None and len(urls) > 1:
        try:
            return list(many(urls))
        except NeedsFetch:      # no Content-Length, or a server without Range
            pass
    return [_body(io, url) for url in urls]


def _json(io: IO, url: str) -> dict | None:
    data = _body(io, url)
    if data is None:
        return None
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _sizes(url: str, what: str, value: object) -> tuple[int, ...]:
    """A list of positive integers in N5's order, reversed into the presented order."""
    if not isinstance(value, list) or not value or \
            not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value):
        raise ValueError(f"{url}/attributes.json: {what} {value!r} is not a list of positive integers")
    return tuple(reversed(value))


def _numbers(value: object, rank: int) -> list[float] | None:
    if not isinstance(value, list) or len(value) != rank or \
            not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    return [float(v) for v in value]


def _nm(unit: object) -> float | None:
    """Nanometres per `unit`, None when it is not a length unit read here."""
    return NM.get(unit.strip().lower().removesuffix("s")) if isinstance(unit, str) else None


def _geometry(url: str, attrs: dict, axes: str) -> tuple[dict[str, float] | None, dict[str, float] | None]:
    """(voxel size, centre of voxel 0), in nm per spatial axis, each None when the dataset does not state it with
    a unit.

    `transform` (COSEM / OpenOrganelle) names its axes in the order of the array as it is presented, the reverse
    of `dimensions`, and gives `scale`, `translate` and `units` in that order. `pixelResolution` (N5 viewer) is
    in N5's order, x first: `{dimensions, unit}`. It gives no position, and is not used when the dataset also has
    `downsamplingFactors` other than 1, because writers disagree on whether it is then this level's voxel size or
    the full resolution's."""
    spatial = [a for a in axes if a in SPATIAL]
    transform = attrs.get("transform")
    if isinstance(transform, dict) and isinstance(transform.get("axes"), list):
        named = [str(a).lower() for a in transform["axes"]]
        if named != spatial:
            raise ValueError(f"{url}: transform.axes {transform['axes']} is not {spatial}, the reverse of N5's "
                             f"dimension order, in which this snippet presents the dataset")
        units = transform.get("units")
        factors = [_nm(u) for u in ([units] * len(spatial) if isinstance(units, str) else
                                    units if isinstance(units, list) and len(units) == len(spatial) else [None])]
        scale = _numbers(transform.get("scale"), len(spatial))
        if None not in factors and scale is not None and min(scale) > 0:
            translate = _numbers(transform.get("translate"), len(spatial))
            return ({a: s * f for a, s, f in zip(spatial, scale, factors)},
                    None if translate is None else {a: t * f for a, t, f in zip(spatial, translate, factors)})
    pixel = attrs.get("pixelResolution")
    down = attrs.get("downsamplingFactors")
    if isinstance(pixel, dict) and (down is None or (isinstance(down, list) and all(v == 1 for v in down))):
        factor = _nm(pixel.get("unit"))
        scale = _numbers(pixel.get("dimensions"), len(spatial))
        if factor is not None and scale is not None and min(scale) > 0:
            return {a: s * factor for a, s in zip(spatial, reversed(scale))}, None
    return None, None


def _offers(io: IO, url: str, attrs: dict | None) -> str:
    """What a url that is no dataset offers: the datasets its `multiscales` name, else s0, s1, ... as far as they
    answer, each with what its own attributes.json says. Nothing is listed: the store has no index."""
    paths: list[str] = []
    scales = (attrs or {}).get("multiscales")
    for multiscale in scales if isinstance(scales, list) else []:
        entries = multiscale.get("datasets") if isinstance(multiscale, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                paths.append(entry["path"])
    found = []
    for path in paths[:LISTED] or [f"s{i}" for i in range(LISTED)]:
        try:
            level = _json(io, f"{url}/{path}/attributes.json")
        except ValueError:
            level = None
        if level is None or "dimensions" not in level:
            if paths:
                continue
            break
        dims = level["dimensions"] if isinstance(level["dimensions"], list) else []
        axes = DEFAULT_AXES.get(len(dims), "")
        try:
            scale, origin = _geometry(url, level, axes)
        except ValueError:
            scale, origin = None, None
        found.append(f"{url}/{path} ({axes or 'reversed dimensions'} {dims[::-1]}, {level.get('dataType')}, voxel "
                     f"size {_fmt(scale) if scale else 'not stated'}, translate "
                     f"{_fmt(origin) if origin else 'not stated'} nm)")
    if not found:
        return f"no dataset was found under it (looked for {', '.join(paths[:LISTED]) or 's0'})"
    return "the datasets under it are " + "; ".join(found)


def _datasets(attrs: dict) -> list[tuple[dict, dict]]:
    """(multiscale, dataset) for every dataset the `multiscales` of an OME-Zarr group's `.zattrs` list."""
    multiscales = attrs.get("multiscales")
    return [(ms, ds) for ms in (multiscales if isinstance(multiscales, list) else []) if isinstance(ms, dict)
            for ds in (ms.get("datasets") if isinstance(ms.get("datasets"), list) else []) if isinstance(ds, dict)]


def _level_paths(attrs: dict) -> list[str]:
    """The dataset paths an OME-Zarr group's `.zattrs` list; empty when it is not an image group."""
    return [str(ds.get("path")) for _, ds in _datasets(attrs)][:LISTED]


def _multiscale(attrs: dict, group: str, path: str, rank: int) -> tuple[str, _Level, list[_Level]]:
    """(axes, the level array `path`, every level of its image) from the `multiscales` of the `.zattrs` of the
    group one directory up: the entry whose `datasets` name the array's directory."""
    listed = _datasets(attrs)
    for ms, ds in listed:
        if str(ds.get("path")).strip("/") == path:
            axes, units = _grid_axes(ms.get("axes"), rank, group)
            return axes, _level(axes, units, ds, ms), [_level(axes, units, d, ms) for m, d in listed if m is ms]
    raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}: params.grid must be a level "
                     "array directly inside an OME-Zarr v2 image group"
                     + (f", whose levels are {_level_paths(attrs)}" if listed else ""))


def _grid_axes(listed: object, rank: int, group: str) -> tuple[str, list[object]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return GRID_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(GRID_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


def _level(axes: str, units: list[object], dataset: dict, multiscale: dict) -> _Level:
    """One dataset's voxel size and the centre of its voxel 0 per spatial axis, in nm: index -> world is the
    dataset's coordinateTransformations in the order written, then the multiscale's own (NGFF 0.4). The voxel
    size is None when a scale is missing, unreadable or not positive, or a spatial axis has no length unit read
    here; the position is None then too, and when a transformation is neither a scale, a translation nor an
    identity, or a translation is unreadable."""
    lists = [dataset.get("coordinateTransformations"), multiscale.get("coordinateTransformations")]
    named = {a: u for a, u in zip(axes, units) if a in SPATIAL}
    found = (json.dumps([tr for listed in lists if isinstance(listed, list) for tr in listed])[:300]
             + f", units {named}")
    path = str(dataset.get("path"))
    scale, origin, scaled, placed = [1.0] * len(axes), [0.0] * len(axes), False, True
    for listed in lists:
        for tr in listed if isinstance(listed, list) else []:
            kind = tr.get("type") if isinstance(tr, dict) else None
            if kind == "scale":
                s = _numbers(tr.get("scale"), len(axes))
                if s is None:
                    return _Level(path, None, None, found)
                scale = [a * b for a, b in zip(scale, s)]
                origin = [a * b for a, b in zip(origin, s)]
                scaled = True
            elif kind == "translation" and _numbers(tr.get("translation"), len(axes)) is not None:
                origin = [a + float(b) for a, b in zip(origin, tr["translation"])]
            elif kind != "identity":
                placed = False
    factor = {a: _nm(u) for a, u in named.items()}
    voxel = {a: s for a, s in zip(axes, scale) if a in SPATIAL}
    if not scaled or not all(v > 0 for v in voxel.values()) or None in factor.values():
        return _Level(path, None, None, found)
    return _Level(path, {a: v * factor[a] for a, v in voxel.items()},
                  {a: o * factor[a] for a, o in zip(axes, origin) if a in SPATIAL} if placed else None, found)


def _fmt(values: dict[str, float]) -> str:
    return " ".join(f"{a} {v:.10g}" for a, v in values.items())


def _whole(ratio: float) -> int:
    """`ratio` as a whole number from 1 up, 0 when it is not one."""
    k = math.floor(ratio + 0.5)
    return k if k >= 1 and abs(ratio - k) <= SCALE_TOLERANCE * k else 0


def _fit(scale: float, origin: float, g_scale: float, g_origin: float) -> _Fit | None:
    """How a dataset with voxel size `scale` and the centre of voxel 0 at `origin` lies along one axis on a grid
    with `g_scale` and `g_origin` (all in nm); None when neither voxel size is a whole multiple of the other.
    Each grid voxel is read from the stored voxel that holds its centre."""
    low, g_low = origin - scale / 2, g_origin - g_scale / 2         # where voxel 0 starts
    k = _whole(scale / g_scale)
    if k:
        edge = (low - g_low) / g_scale                              # stored voxel 0 starts here, in grid voxels
        first = math.floor(edge + 0.5)
        return _Fit(True, k, first, 0, edge - first, low - (g_low + first * g_scale))
    k = _whole(g_scale / scale)
    if k:
        edge = (g_low - low) / scale                                # grid voxel 0 starts here, in stored voxels
        first = math.floor(edge + 0.5)
        residual = edge - first
        # the centre lies factor / 2 + residual stored voxels on from `first`; with no residual and an even
        # factor that is the edge between two of them, and the upper one is read
        pick = k // 2 if k % 2 or residual > -ON_EDGE else k // 2 - 1
        return _Fit(False, k, first, pick, residual, (low + first * scale) - g_low)
    return None


def _placement(ds: _Dataset, origin: dict[str, float], grid: _Grid, accepted: float) -> dict[str, _Fit]:
    """How `ds`, with the centre of its voxel 0 at `origin`, lies on `grid` for each spatial axis. Both must have
    the same spatial axes, the voxel size of one must be a whole multiple of the other's on each axis, their voxel
    edges must coincide to within `accepted` of a voxel of the finer one, and the dataset must overlap the grid;
    otherwise ValueError, naming what each has and what would fit."""
    own, theirs = ds.spatial(), grid.spatial()
    if sorted(own) != sorted(theirs):
        raise ValueError(f"{ds.url} has the spatial axes {''.join(own)} ({ds.axes} {ds.shape}), params.grid "
                         f"{grid.url} has {''.join(theirs)} ({grid.axes} {grid.shape}); a dataset is only placed "
                         "on a grid with its own spatial axes")
    if grid.level.scale is None or grid.level.origin is None:
        raise ValueError("params.grid needs a multiscales scale and translation this snippet can read, with a "
                         f"length unit on each spatial axis; {grid.url} has {grid.level.text()}")
    scale = ds.scale
    assert scale is not None
    both = f"{ds.url} has {ds.text(origin)}; params.grid {grid.url} has {grid.level.text()}"

    def fits(level: _Level) -> dict[str, _Fit] | None:
        """The dataset on `level` of the grid's image; None when a voxel size ratio is not whole or not known."""
        if level.scale is None or level.origin is None:
            return None
        found: dict[str, _Fit] = {}
        for a in own:
            one = _fit(scale[a], origin[a], level.scale[a], level.origin[a])
            if one is None:
                return None
            found[a] = one
        return found

    def ratios(found: dict[str, _Fit] | None) -> str:
        return " ".join(f"{a} {fit.text()}" for a, fit in found.items()) if found else "no whole factor"

    fit = fits(grid.level)
    if fit is None:
        listed = [(lv, fits(lv)) for lv in grid.levels[:LISTED]]
        levels = "; ".join(f"{lv.path}: {lv.text()} [{ratios(found)}]" for lv, found in listed)
        fitting = [lv.path for lv, found in listed if found]
        raise ValueError("a dataset is only placed on a grid whose voxel size is a whole fraction or a whole "
                         f"multiple of its own on each spatial axis: {both}. The levels of the grid's image are "
                         f"{levels} (*k: a stored voxel fills k grid voxels; /k: a grid voxel reads one stored "
                         "voxel in k). " + (f"The dataset can be placed on {', '.join(fitting)}" if fitting else
                                            "The dataset can be placed on none of them"))
    apart = (f"{_fmt({a: abs(f.residual) for a, f in fit.items()})} of a voxel of the finer grid (its voxel edges "
             f"lie {_fmt({a: f.off for a, f in fit.items()})} nm from the nearest edges of the grid's voxels)")
    worst = max(abs(f.residual) for f in fit.values())
    if worst > accepted + 1e-9:
        needed = math.ceil(worst * 1000 - 1e-6) / 1000
        how = (f"set params.residual to at least {needed:g} (with a reason in the binding) to read each grid voxel "
               "from the stored voxel that holds its centre all the same"
               if needed <= RESIDUAL_MAX else
               f"params.residual accepts {RESIDUAL_MAX} at most, so this dataset cannot be placed on this level "
               "by this translate")
        raise ValueError(f"the dataset's voxels do not lie on the grid's (factors {ratios(fit)}): they are {apart}, "
                         f"and {accepted:g} is accepted; {how}. {both}")
    for a, f in fit.items():
        lo, hi = f.span(own[a])
        if hi <= 0 or lo >= theirs[a] or hi <= lo:
            spans = _fmt({b: g.span(own[b])[0] for b, g in fit.items()})
            ends = _fmt({b: g.span(own[b])[1] for b, g in fit.items()})
            raise ValueError(f"the dataset ({_fmt(own)} voxels, factors {ratios(fit)}) would fill the grid indices "
                             f"from {spans} up to {ends}, wholly outside the grid ({_fmt(theirs)} voxels): {both}")
    return fit


def _origin(params: dict, ds: _Dataset) -> dict[str, float]:
    """The centre of the dataset's voxel 0 in nm per spatial axis: its own `transform.translate`, with the axes
    `params.translate` names replaced by what it gives."""
    spatial = list(ds.spatial())
    stated = f"{ds.url} has the spatial axes {' '.join(spatial)} and states {ds.text()}"
    given = params.get("translate")
    if given is None:
        given = {}
    elif (not isinstance(given, dict) or not given or any(a not in spatial for a in given)
          or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                 for v in given.values())):
        raise ValueError("params.translate must map spatial axes of the dataset to the centre of its voxel 0 in "
                         f"nm, e.g. {{{', '.join(f'{a}: 0' for a in spatial)}}}, got {given!r}; {stated}")
    if ds.scale is None:
        raise ValueError("params.grid needs the dataset's voxel size with a unit, from 'transform' (axes, scale, "
                         f"units) or 'pixelResolution' in its attributes.json; {stated}")
    origin = {**(ds.origin or {}), **{a: float(v) for a, v in given.items()}}
    lacking = [a for a in spatial if a not in origin]
    if lacking:
        raise ValueError("params.grid needs the position of the dataset's voxel 0 on every spatial axis, from "
                         "'transform.translate' in its attributes.json or from params.translate; none is given "
                         f"for {' '.join(lacking)}; {stated}")
    return {a: origin[a] for a in spatial}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    ds = _Dataset(io, src.urls[0])
    grid, residual = src.params.get("grid"), src.params.get("residual")
    if grid is None:
        for key in ("residual", "translate"):
            if src.params.get(key) is not None:
                raise ValueError(f"params.{key} says how the dataset lies on the voxels of params.grid; it is set "
                                 "without params.grid")
        return _N5Array(io, ds, None, None)
    if not isinstance(grid, str) or not grid:
        raise ValueError(f"params.grid must be the url of a level array of an OME-Zarr v2 image, got {grid!r}")
    if residual is None:
        residual = RESIDUAL
    elif isinstance(residual, bool) or not isinstance(residual, (int, float)) or not 0 <= residual <= RESIDUAL_MAX:
        raise ValueError(f"params.residual must be a number from 0 to {RESIDUAL_MAX}, the part of a voxel of the "
                         f"finer of the two grids that their voxel edges may lie apart, got {residual!r}")
    origin = _origin(src.params, ds)
    onto = _Grid(io, grid)
    return _N5Array(io, ds, _placement(ds, origin, onto, float(residual)), onto)
