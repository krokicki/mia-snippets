"""One N5 dataset at a plain HTTP(S) URL, read block by block without a directory listing.

The URL is the dataset's directory or its `attributes.json` object. Everything comes from `attributes.json`:
`dimensions`, `blockSize`, `dataType` and `compression`. N5 counts its dimensions with the first one fastest
(x, y, z), so the array is presented in the reverse order (z, y, x), the order numpy reads the blocks in. Block
objects are named `<dataset>/<i0>/<i1>/...` by their grid position in N5's order (x/y/z), so no directory listing
is needed; an object the server answers 404 for is a block that was never written and reads as 0. Each block
states its own size in a header, and an edge block may be cut to the dataset or written whole. The voxel size
comes from `transform.scale` (the COSEM / OpenOrganelle convention) or `pixelResolution`. With `params.grid` the
array is presented on another dataset's voxel grid, at the index the two `transform.translate` put it: a label
that is an offset crop of its raw then has the raw's shape.
"""
import bz2
import json
import lzma
import struct
import zlib
from typing import Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-i357"
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
DEFAULT_AXES = {2: "yx", 3: "zyx"}      # by rank, in the presented (reversed) order, when attributes name none
CACHE_BYTES = 128 << 20                 # decoded blocks kept per array (most recently used)
DECODERS: dict[str, Callable[[bytes], bytes] | None] = {    # by compression.type
    "raw": None,
    "gzip": lambda b: zlib.decompress(b, 47),               # gzip, or zlib when the writer set useZlib
    "bzip2": bz2.decompress,
    "xz": lzma.decompress,
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "zstandard": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
NM = {      # nanometres per unit, for the units a transform or pixelResolution names
    "nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "nanometre": 1.0, "nanometres": 1.0,
    "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3,
    "micrometre": 1e3, "micrometres": 1e3,
    "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6, "millimetre": 1e6, "millimetres": 1e6,
    "angstrom": 0.1, "angstroms": 0.1, "å": 0.1,
}
MODES = {1: "varlength (label multisets)", 2: "object"}     # block header modes this snippet does not read


class _Dataset:
    """`attributes.json` of one N5 dataset, with every per-dimension list reversed into the presented order."""

    def __init__(self, io: IO, url: str, what: str = "the url"):
        self.url = _dataset_url(url)
        attrs = _json(io, f"{self.url}/attributes.json")
        if attrs is None:
            raise FileNotFoundError(f"{self.url}/attributes.json not found (HTTP 404): {what} must be an N5 "
                                    "dataset's directory or its attributes.json")
        self.keys = sorted(attrs)
        dims, block = attrs.get("dimensions"), attrs.get("blockSize")
        if dims is None or block is None or attrs.get("dataType") is None:
            raise ValueError(f"{self.url} is not an N5 dataset (its attributes.json has no dimensions, blockSize "
                             f"and dataType): {what} must be one dataset, not a group. {_offers(self.url, attrs)}")
        if not _whole(dims, 1) or not _whole(block, 1) or len(dims) != len(block):
            raise ValueError(f"{self.url}: dimensions {dims!r} with blockSize {block!r}")
        self.shape = tuple(int(n) for n in reversed(dims))
        self.chunks = tuple(int(n) for n in reversed(block))
        if attrs["dataType"] not in DTYPES:
            raise ValueError(f"{self.url}: dataType {attrs['dataType']!r} is not one of {list(DTYPES)}")
        self.dtype = np.dtype(attrs["dataType"])
        self.stored = self.dtype.newbyteorder(">")      # N5 blocks are big-endian
        compression = attrs.get("compression")
        if compression is None and isinstance(attrs.get("compressionType"), str):   # N5 before 2.0
            compression = {"type": attrs["compressionType"]}
        kind = compression.get("type") if isinstance(compression, dict) else None
        if kind not in DECODERS:
            raise ValueError(f"{self.url}: compression {compression!r} is not one of the types {sorted(DECODERS)}")
        self.decode = DECODERS[kind]
        rank = len(self.shape)
        self.named, self.scale, self.translate = _transform(attrs.get("transform"), rank)
        if self.scale is None:
            self.scale = _pixel_resolution(attrs.get("pixelResolution"), rank)


class _N5Array:
    def __init__(self, io: IO, ds: _Dataset, axes: str, grid: _Dataset | None):
        self._io, self._d = io, ds
        self.axes = axes
        self.dtype = ds.dtype
        self.access = "chunk"
        self._shift = (0,) * len(ds.shape)          # index of this dataset's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = ds.shape
        if grid is not None:
            self._shift, self.shape = _placement(ds, grid), grid.shape
        spatial = [(a, s) for a, s in zip(axes, ds.scale or ()) if a in "zyx"]
        self.voxel_size_nm = {a: s for a, s in spatial} if spatial and all(s > 0 for _, s in spatial) else None
        self._missing: set[str] = set()             # block keys the server answered 404 for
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
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored dataset or its blocks is 0."""
        d = self._d
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        # the same box in the stored dataset's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, d.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // c, (h - 1) // c + 1) for l, h, c in zip(a_lo, a_hi, d.chunks)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            cidx = [s[i] for s, i in zip(spans, idx)]
            block = self._block(cidx)
            if block is None:
                continue
            src, dst = [], []
            for k, c, held, l, h, s, o in zip(cidx, d.chunks, block.shape, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * c), min(h, k * c + held)       # in the stored dataset's index
                src.append(slice(start - k * c, max(stop, start) - k * c))
                dst.append(slice(start + s - o, max(stop, start) + s - o))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, cidx: list[int]) -> np.ndarray | None:
        """One decoded block in the presented order, of the size its header states (an edge block may be cut to
        the dataset), or None when it was never written."""
        d = self._d
        key = "/".join(str(k) for k in reversed(cidx))      # N5 names a block by its grid position, x first
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)         # most recently used last
            return self._cache[key]
        url = f"{d.url}/{key}"
        body = _body(self._io, url)
        if body is None:
            self._missing.add(key)
            return None
        rank = len(d.shape)
        if len(body) < 4 + 4 * rank:
            raise ValueError(f"{url}: {len(body)} bytes, shorter than the header of an N5 block of rank {rank}")
        mode, ndim = struct.unpack(">HH", body[:4])
        if mode != 0:
            raise ValueError(f"{url}: N5 block mode {mode} ({MODES.get(mode, 'unknown')}); this snippet reads "
                             "mode 0, the default")
        if ndim != rank:
            raise ValueError(f"{url}: the block header states {ndim} dimensions, the dataset has {rank}")
        held = struct.unpack(f">{rank}I", body[4:4 + 4 * rank])[::-1]
        if any(not 1 <= h <= c for h, c in zip(held, d.chunks)):
            raise ValueError(f"{url}: the block header states {held[::-1]} voxels, blockSize is {d.chunks[::-1]}")
        data = body[4 + 4 * rank:]
        if d.decode is not None:
            data = d.decode(data)
        want = int(np.prod(held)) * d.stored.itemsize
        if len(data) != want:
            raise ValueError(f"{url}: {len(data)} bytes decoded, a {d.dtype} block of {held[::-1]} holds {want}")
        block = np.frombuffer(data, d.stored).reshape(held).astype(d.dtype, copy=False)
        self._cache[key] = block
        while len(self._cache) > 1 and sum(b.nbytes for b in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its `attributes.json`."""
    url = url.rstrip("/")
    return url[:-len("/attributes.json")] if url.endswith("/attributes.json") else url


def _body(io: IO, url: str) -> bytes | None:
    """The whole object, or None when the server says 404 (in an N5 dataset: this block was never written)."""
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


def _whole(value: object, low: int) -> bool:
    """A non-empty list of integers, none below `low`."""
    return isinstance(value, list) and bool(value) and \
        all(isinstance(v, int) and not isinstance(v, bool) and v >= low for v in value)


def _numbers(value: object, rank: int) -> list[float] | None:
    """A list with one number per dimension, else None."""
    if not isinstance(value, list) or len(value) != rank:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    return [float(v) for v in value]


def _factors(units: object, rank: int) -> list[float] | None:
    """Nanometres per unit for each dimension, from one unit name or a list of them; None when one is unknown."""
    names = [units] * rank if isinstance(units, str) else units
    if not isinstance(names, list) or len(names) != rank:
        return None
    if not all(isinstance(u, str) and u.strip().lower() in NM for u in names):
        return None
    return [NM[u.strip().lower()] for u in names]


def _transform(t: object, rank: int) -> tuple[str | None, tuple[float, ...] | None, tuple[float, ...] | None]:
    """A COSEM `transform` attribute as (axes, scale in nm, translate in nm), each in the presented order and
    None when the attribute does not give it. `order` says which way its lists run: `C` is the presented order
    (z, y, x for dimensions x, y, z), `F` is N5's."""
    if not isinstance(t, dict):
        return None, None, None
    flip = slice(None, None, -1) if t.get("order", "C") == "F" else slice(None)
    names = t.get("axes")
    named = None
    if isinstance(names, list) and len(names) == rank and all(isinstance(a, str) for a in names):
        named = "".join(a.strip().lower() if len(a.strip()) == 1 else "?" for a in names)[flip]
    factors = _factors(t.get("units"), rank)
    scale, translate = _numbers(t.get("scale"), rank), _numbers(t.get("translate"), rank)
    in_nm = [None if v is None or factors is None else tuple(n * f for n, f in zip(v, factors))[flip]
             for v in (scale, translate)]
    return named, in_nm[0], in_nm[1]


def _pixel_resolution(p: object, rank: int) -> tuple[float, ...] | None:
    """`pixelResolution` {dimensions (N5 order), unit} in nm in the presented order; None without a known unit."""
    if not isinstance(p, dict):
        return None
    values, factors = _numbers(p.get("dimensions"), rank), _factors(p.get("unit"), rank)
    if values is None or factors is None:
        return None
    return tuple(v * f for v, f in zip(values, factors))[::-1]


def _offers(url: str, attrs: dict) -> str:
    """What a group's attributes.json says about the datasets below it, for the error that refuses a group."""
    found = []
    scales = attrs.get("multiscales")
    for m in scales if isinstance(scales, list) else []:
        for d in m.get("datasets", []) if isinstance(m, dict) else []:
            if isinstance(d, dict) and isinstance(d.get("path"), str):
                t = d.get("transform") if isinstance(d.get("transform"), dict) else {}
                found.append(f"{url}/{d['path']} (scale {t.get('scale')} {t.get('units')} along {t.get('axes')})")
    if found:
        return "It is a multiscale group; its datasets are: " + "; ".join(found[:40])
    return (f"Its attributes.json has the keys {sorted(attrs)[:40]}, which name no datasets, and the store has no "
            "directory listing: give the url of the directory whose attributes.json has dimensions")


def _placement(ds: _Dataset, grid: _Dataset) -> tuple[int, ...]:
    """Index on `grid` of `ds`'s voxel 0: (translate - grid translate) / scale, which must be whole voxels."""
    if len(ds.shape) != len(grid.shape):
        raise ValueError(f"{ds.url} has rank {len(ds.shape)}, params.grid {grid.url} has rank {len(grid.shape)}")
    for d in (ds, grid):
        if d.translate is None or d.scale is None or min(d.scale) <= 0:
            raise ValueError("params.grid needs a 'transform' attribute with scale, translate and units (nm, um, "
                             f"mm or angstrom; one entry per dimension) on both datasets; {d.url} gives scale "
                             f"{d.scale} and translate {d.translate} in nm, and its attributes.json has the keys "
                             f"{d.keys}")
    if any(abs(a - b) > 1e-6 * b for a, b in zip(ds.scale, grid.scale)):
        raise ValueError(f"{ds.url} has scale {ds.scale} nm, params.grid {grid.url} has {grid.scale} nm; a "
                         "dataset is only placed on a grid of its own voxel size (the level of the grid's "
                         "multiscale group with that scale)")
    shift = [(t - g) / s for t, g, s in zip(ds.translate, grid.translate, ds.scale)]
    if any(abs(s - round(s)) > 1e-6 for s in shift):
        raise ValueError(f"{ds.url} translate {ds.translate} nm is not a whole number of voxels from params.grid "
                         f"{grid.url} translate {grid.translate} nm at scale {ds.scale} nm ({shift} voxels)")
    return tuple(int(round(s)) for s in shift)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one dataset, got {len(src.urls)} urls")
    ds = _Dataset(io, src.urls[0])
    rank = len(ds.shape)
    axes = src.params.get("axes")
    if axes is None:
        named = ds.named if ds.named is not None and set(ds.named) <= set("czyx") and \
            len(set(ds.named)) == rank else None
        axes = named or DEFAULT_AXES.get(rank)
        if axes is None:
            raise ValueError(f"{ds.url} has dimensions {ds.shape[::-1]}, presented reversed as {ds.shape}, and "
                             f"its transform names the axes {ds.named!r}; set params.axes (one czyx letter per "
                             "dimension of the reversed shape, with a reason in the binding)")
    if not isinstance(axes, str) or len(axes) != rank or not set(axes) <= set("czyx") or len(set(axes)) != rank:
        raise ValueError(f"params.axes {axes!r} does not give one distinct czyx letter per dimension of the "
                         f"presented shape {ds.shape} (the dataset's dimensions {ds.shape[::-1]} reversed"
                         + (f"; its transform names them {ds.named!r}" if ds.named else "") + ")")
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an N5 dataset, got {grid!r}")
    return _N5Array(io, ds, axes, _Dataset(io, grid, "params.grid") if grid is not None else None)
