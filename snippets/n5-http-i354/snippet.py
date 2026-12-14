"""One N5 dataset (one scale level of a group) at a plain HTTP(S) URL, read block by block without a listing.

The URL is the dataset's directory or its `attributes.json` object. Everything comes from that document:
`dimensions`, `blockSize`, `dataType` and `compression`, all in N5's order (x first). Block objects are named
`<dataset>/<i0>/<i1>/.../<in>` by grid position in that order, so a store with no directory index (an S3 bucket
over https) works; a block the server answers 404 for was never written and reads as 0. A block is its N5 header
(mode, rank, the block's own size) followed by the compressed voxels, big-endian with the first dimension
fastest. The array is presented with the dimensions reversed (x, y, z stored is `zyx`). The voxel size comes from
`transform.scale` or `pixelResolution`. With `params.grid` the array is presented on another dataset's voxel
grid, at the voxel `transform.translate` puts it nearest to.
"""
import bz2
import json
import lzma
import math
import struct
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-i354"
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # by rank, the reverse of N5's x, y[, z[, c]]
CACHE_BYTES = 128 << 20                          # decoded blocks kept per array (most recently used)
LEVELS = 16                                      # levels s0, s1, ... looked for under a url that is no dataset
NM = {"nm": 1.0, "nanometer": 1.0, "nanometre": 1.0,
      "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "micrometer": 1e3, "micrometre": 1e3,
      "mm": 1e6, "millimeter": 1e6, "millimetre": 1e6,
      "angstrom": 0.1, "å": 0.1}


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
    """The `attributes.json` of one dataset, with every per-dimension list reversed into the presented order."""

    def __init__(self, io: IO, url: str):
        self.url = _dataset_url(url)
        attrs = _json(io, f"{self.url}/attributes.json")
        if attrs is None:
            raise FileNotFoundError(f"{self.url}/attributes.json not found (HTTP 404): the url must be an N5 "
                                    f"dataset's directory or its attributes.json; {_levels(io, self.url)}")
        if "dimensions" not in attrs:
            raise ValueError(f"{self.url}/attributes.json has no 'dimensions' (keys {sorted(attrs)}): it is an N5 "
                             f"group, and this snippet reads one dataset of it; {_levels(io, self.url, attrs)}")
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
        self.axes = DEFAULT_AXES.get(len(self.shape))
        if self.axes is None:
            raise ValueError(f"{self.url} has {len(self.shape)} dimensions {attrs['dimensions']}; this snippet "
                             "reads 2 (x, y), 3 (x, y, z) or 4 (x, y, z, channel)")
        self.scale, self.translate = _geometry(self.url, attrs, self.axes)


class _N5Array:
    def __init__(self, io: IO, ds: _Dataset, grid: _Dataset | None):
        self._io, self._d = io, ds
        self.axes: str = ds.axes
        self.dtype = ds.dtype
        self.access = "chunk"
        self._shift = (0,) * len(ds.shape)          # index of this dataset's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = ds.shape
        if grid is not None:
            self._shift, self.shape = _placement(io, ds, grid), grid.shape
        spatial = {a: s for a, s in zip(ds.axes, ds.scale or ()) if a in "zyx"}
        self.voxel_size_nm = spatial or None
        self._missing: set[str] = set()             # block names the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks, oldest first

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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the dataset, or in a block that was never
        written, is 0."""
        d = self._d
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        # the same box in the dataset's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, d.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // b, (h - 1) // b + 1) for l, h, b in zip(a_lo, a_hi, d.block)]
        for at in np.ndindex(*[len(span) for span in spans]):
            grid = [span[i] for span, i in zip(spans, at)]
            block = self._block(grid)
            if block is None:
                continue
            src, dst = [], []
            for k, b, n, l, h, s, o in zip(grid, d.block, block.shape, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * b), min(h, k * b + n)      # in the dataset's own index
                src.append(slice(start - k * b, max(stop, start) - k * b))
                dst.append(slice(start + s - o, max(stop, start) + s - o))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, grid: list[int]) -> np.ndarray | None:
        """One decoded block, of the size its own header gives (an edge block may be cut at the dataset's end or
        padded to blockSize), or None when it was never written."""
        d = self._d
        name = "/".join(str(k) for k in reversed(grid))     # N5 names a block by grid position, x first
        if name in self._missing:
            return None
        if name in self._cache:
            self._cache[name] = self._cache.pop(name)       # most recently used last
            return self._cache[name]
        data = _body(self._io, f"{d.url}/{name}")
        if data is None:
            self._missing.add(name)
            return None
        block = _decode(data, d, f"{d.url}/{name}")
        self._cache[name] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _decode(data: bytes, d: _Dataset, url: str) -> np.ndarray:
    """A block object as an array in the presented order: its header, then the voxels through the compression."""
    rank = len(d.block)
    if len(data) < 4:
        raise ValueError(f"{url}: {len(data)} bytes, shorter than an N5 block header")
    mode, ndim = struct.unpack(">HH", data[:4])
    if mode not in (0, 1) or ndim != rank or len(data) < 4 + 4 * ndim + 4 * mode:
        raise ValueError(f"{url}: N5 block header with mode {mode} and {ndim} dimensions in {len(data)} bytes; "
                         f"this snippet reads modes 0 and 1 of a dataset of {rank} dimensions")
    size = struct.unpack(f">{ndim}I", data[4:4 + 4 * ndim])
    held = tuple(reversed(size))
    if min(held) < 1 or any(n > b for n, b in zip(held, d.block)):
        raise ValueError(f"{url}: its header gives a block of {list(size)}, the dataset's blockSize is "
                         f"{list(reversed(d.block))}")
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


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its attributes.json url."""
    url = url.rstrip("/")
    return url[:-len("/attributes.json")] if url.endswith("/attributes.json") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in an N5 store: this key was never written)."""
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


def _factors(units: object, rank: int) -> list[float] | None:
    """Nanometres per unit for each of `rank` dimensions, from one unit name or a list of them."""
    names = [units] * rank if isinstance(units, str) else units
    if not isinstance(names, list) or len(names) != rank:
        return None
    factors = [NM.get(u.strip().lower().removesuffix("s")) if isinstance(u, str) else None for u in names]
    return None if None in factors else factors


def _geometry(url: str, attrs: dict, axes: str) -> tuple[tuple[float, ...] | None, tuple[float, ...] | None]:
    """(voxel size, position of voxel 0), in nm per presented dimension (0 for c), each None when the dataset
    does not state it with a unit.

    `transform` (COSEM / OpenOrganelle) names its axes in the order of the array as it is presented, the reverse
    of `dimensions`, and gives `scale`, `translate` and `units` in that order. `pixelResolution` (N5 viewer) is
    in N5's order, x first: `{dimensions, unit}`. It is not used when the dataset also has `downsamplingFactors`
    other than 1, because writers disagree on whether it is then this level's voxel size or the full resolution's.
    """
    spatial = [a for a in axes if a in "zyx"]
    lead = (0.0,) * (len(axes) - len(spatial))
    transform = attrs.get("transform")
    if isinstance(transform, dict) and isinstance(transform.get("axes"), list):
        named = [str(a).lower() for a in transform["axes"]]
        if named != spatial:
            raise ValueError(f"{url}: transform.axes {transform['axes']} is not {spatial}, the reverse of N5's "
                             f"dimension order, in which this snippet presents the dataset")
        factors = _factors(transform.get("units"), len(spatial))
        scale = _numbers(transform.get("scale"), len(spatial))
        if factors is not None and scale is not None and min(scale) > 0:
            translate = _numbers(transform.get("translate"), len(spatial))
            return (lead + tuple(s * f for s, f in zip(scale, factors)),
                    None if translate is None else lead + tuple(t * f for t, f in zip(translate, factors)))
    pixel = attrs.get("pixelResolution")
    down = attrs.get("downsamplingFactors")
    if isinstance(pixel, dict) and (down is None or (isinstance(down, list) and all(v == 1 for v in down))):
        factors = _factors(pixel.get("unit"), len(spatial))
        scale = _numbers(pixel.get("dimensions"), len(spatial))
        if factors is not None and scale is not None and min(scale) > 0:
            return lead + tuple(s * f for s, f in zip(reversed(scale), reversed(factors))), None
    return None, None


def _levels(io: IO, url: str, attrs: dict | None = None) -> str:
    """What a url that is no dataset offers: the datasets its `multiscales` name, else s0, s1, ... as far as they
    answer, each with what its own attributes.json says. Nothing is listed: the store has no index."""
    paths: list[str] = []
    for scales in (attrs or {}).get("multiscales") or []:
        for entry in (scales.get("datasets") if isinstance(scales, dict) else None) or []:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                paths.append(entry["path"])
    found = []
    for path in paths[:LEVELS] or [f"s{i}" for i in range(LEVELS)]:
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
            scale = _geometry(url, level, axes)[0]
        except ValueError:
            scale = None
        found.append(f"{url}/{path} ({axes or 'reversed dimensions'} {dims[::-1]}, {level.get('dataType')}, voxel "
                     f"size nm {[s for a, s in zip(axes, scale) if a in 'zyx'] if scale else 'not stated'})")
    if not found:
        return f"no dataset was found under it (looked for {', '.join(paths[:LEVELS]) or 's0'})"
    return "the datasets under it are " + "; ".join(found)


def _placement(io: IO, ds: _Dataset, grid: _Dataset) -> tuple[int, ...]:
    """Index on `grid` of the voxel nearest to `ds`'s voxel 0: (translate - grid translate) / voxel size, rounded.
    The two must have one voxel size; what is left after rounding, at most half a voxel, is not resampled away."""
    if len(ds.shape) != len(grid.shape):
        raise ValueError(f"{ds.url} has {len(ds.shape)} dimensions, params.grid {grid.url} has {len(grid.shape)}")
    for d in (ds, grid):
        if d.scale is None or d.translate is None:
            raise ValueError(f"params.grid needs 'transform' with axes, scale, translate and units in the "
                             f"attributes.json of both datasets; {d.url} states voxel size "
                             f"{d.scale and list(d.scale)} and translate {d.translate and list(d.translate)}")
    if any(abs(a - b) > 1e-6 * b for a, b in zip(ds.scale, grid.scale) if b):
        parent = ds.url.rsplit("/", 1)[0]
        try:
            beside = _levels(io, parent, _json(io, f"{parent}/attributes.json"))
        except ValueError:
            beside = "its group could not be read"
        raise ValueError(f"{ds.url} has voxel size {list(ds.scale)} nm, params.grid {grid.url} has "
                         f"{list(grid.scale)} nm; a dataset is only placed on a grid of its own voxel size, so "
                         f"bind the level that has it. Of {parent}: {beside}")
    return tuple(math.floor((t - g) / s + 0.5) if s else 0
                 for t, g, s in zip(ds.translate, grid.translate, ds.scale))


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    ds = _Dataset(io, src.urls[0])
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an N5 dataset, got {grid!r}")
    return _N5Array(io, ds, _Dataset(io, grid) if grid is not None else None)
