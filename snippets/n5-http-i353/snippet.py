"""One N5 dataset at a plain HTTP(S) URL, read block by block without a directory listing.

The URL is the dataset's directory or its `attributes.json`. Block paths are derived from `attributes.json`
(`dimensions`, `blockSize`), so a store with no directory index (an S3 bucket over https) works; a block object
the server answers 404 for is an unwritten block and reads as 0. N5 lists its dimensions fastest first (x, y, z);
the array is presented in the reverse order (z, y, x), which is the order of a block's voxels read as C order.
Voxel size comes from `transform.scale` (the COSEM / OpenOrganelle attributes) or `pixelResolution`. With
`params.grid` the array is presented on another dataset's voxel grid, at the index its `transform.translate`
puts it: a label that is an offset crop of its raw then has the raw's shape.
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

DEFAULT_AXES = {2: "yx", 3: "zyx"}      # by rank, in presented order, when the dataset names no axes itself
CACHE_BYTES = 128 << 20                  # decoded blocks kept per array (most recently used)
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
DECODERS: dict[str, Callable[[bytes], bytes]] = {
    "raw": bytes,
    "gzip": lambda b: zlib.decompress(b, 47),       # gzip, or zlib when the dataset was written with useZlib
    "bzip2": bz2.decompress,
    "xz": lzma.decompress,
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstandard": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
}
NM_PER_UNIT = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "nanometre": 1.0, "nanometres": 1.0,
               "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
               "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3,
               "mm": 1e6, "millimeter": 1e6, "millimeters": 1e6, "millimetre": 1e6, "millimetres": 1e6,
               "angstrom": 0.1, "angstroms": 0.1, "å": 0.1}


class _Meta:
    """`attributes.json` of one N5 dataset. Every per-axis tuple is in presented order: N5's dimensions reversed."""

    def __init__(self, io: IO, url: str):
        self.url = _dataset_url(url)
        attrs = _json(io, f"{self.url}/attributes.json")
        if attrs is None:
            raise FileNotFoundError(f"{self.url}/attributes.json not found (HTTP 404): the url must be an N5 "
                                    "dataset directory or its attributes.json")
        if "dimensions" not in attrs:
            raise ValueError(f"{self.url} is an N5 group, not a dataset (its attributes.json has no 'dimensions'; "
                             f"keys: {sorted(attrs)}). {_offered(self.url, attrs)}")
        try:
            dims = [int(n) for n in attrs["dimensions"]]            # N5 order: the fastest dimension first
            block = [int(n) for n in attrs["blockSize"]]
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{self.url}: dimensions {attrs.get('dimensions')!r} with blockSize "
                             f"{attrs.get('blockSize')!r}") from None
        if not dims or len(block) != len(dims) or min(block) < 1 or min(dims) < 0:
            raise ValueError(f"{self.url}: dimensions {dims} with blockSize {block}")
        self.shape = tuple(reversed(dims))
        self.block = tuple(reversed(block))
        if attrs.get("dataType") not in DTYPES:
            raise ValueError(f"{self.url}: dataType {attrs.get('dataType')!r} is not one of {list(DTYPES)}")
        self.stored = np.dtype(attrs["dataType"]).newbyteorder(">")     # N5 blocks are big-endian
        compression = attrs.get("compression")
        kind = compression.get("type") if isinstance(compression, dict) else attrs.get("compressionType")
        if kind not in DECODERS:
            raise ValueError(f"{self.url}: compression {compression if compression is not None else kind!r} is "
                             f"not one of {sorted(DECODERS)}")
        self.decode: Callable[[bytes], bytes] = DECODERS[kind]
        rank = len(dims)
        transform = attrs.get("transform") if isinstance(attrs.get("transform"), dict) else {}
        # the transform's lists are in presented order when it says order C (as COSEM writes), in N5 order for F
        flip = transform.get("order") == "F"
        t_axes = _listed(transform.get("axes"), rank, flip)
        units = _listed(transform.get("units"), rank, flip)
        self.named: str | None = None       # the axes the dataset names itself, when they are czyx letters
        if t_axes is not None and all(isinstance(a, str) for a in t_axes):
            named = "".join(a.lower() for a in t_axes)
            if len(named) == rank and len(set(named)) == rank and set(named) <= set("czyx"):
                self.named = named
        per_nm = _factors(units, rank)
        self.scale_nm = _scaled(_numbers(_listed(transform.get("scale"), rank, flip)), per_nm)
        self.translate_nm = _scaled(_numbers(_listed(transform.get("translate"), rank, flip)), per_nm)
        if self.scale_nm is None:           # N5-viewer's attribute, in N5 order: {"dimensions": [...], "unit": ...}
            res = attrs.get("pixelResolution")
            if isinstance(res, dict):
                self.scale_nm = _scaled(_numbers(_listed(res.get("dimensions"), rank, True)),
                                        _factors([res.get("unit")] * rank, rank))
        self.offered = sorted(k for k in ("transform", "pixelResolution") if k in attrs)


class _N5Array:
    def __init__(self, io: IO, meta: _Meta, axes: str, grid: _Meta | None):
        self._io, self._m = io, meta
        self.axes = axes
        self.dtype = meta.stored.newbyteorder("=")
        self.access = "chunk"
        self._shift = (0,) * len(meta.shape)        # index of this array's voxel 0 on the presented grid
        self.shape: tuple[int, ...] = meta.shape
        if grid is not None:
            self._shift, self.shape = _placement(meta, grid), grid.shape
        spatial = [(a, s) for a, s in zip(axes, meta.scale_nm or ()) if a in "zyx"]
        self.voxel_size_nm = {a: s for a, s in spatial} if spatial and all(s > 0 for _, s in spatial) else None
        self._missing: set[str] = set()             # block paths the server answered 404 for
        self._cache: dict[str, np.ndarray] = {}     # decoded blocks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [region.get(a, slice(None)) for a in self.axes]
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self.shape)]     # an int out of range raises IndexError, like numpy
        if any(len(p) == 0 for p in picks):
            out = np.empty([len(p) for p in picks], self.dtype)
        else:
            lo = [min(p[0], p[-1]) for p in picks]
            hi = [max(p[0], p[-1]) + 1 for p in picks]
            out = self._box(lo, hi)
            for i, p in enumerate(picks):
                if p.step != 1:
                    out = np.take(out, np.asarray(p) - lo[i], axis=i)
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the presented grid; whatever lies outside the stored dataset is 0."""
        m = self._m
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        # the same box in the stored dataset's own index, clipped to its extent
        a_lo = [max(l - s, 0) for l, s in zip(lo, self._shift)]
        a_hi = [min(h - s, n) for h, s, n in zip(hi, self._shift, m.shape)]
        if any(h <= l for l, h in zip(a_lo, a_hi)):
            return out
        spans = [range(l // b, (h - 1) // b + 1) for l, h, b in zip(a_lo, a_hi, m.block)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            bidx = [s[i] for s, i in zip(spans, idx)]
            block = self._block(bidx)
            if block is None:
                continue
            src, dst = [], []
            for k, b, n, l, h, s, o in zip(bidx, m.block, block.shape, a_lo, a_hi, self._shift, lo):
                start, stop = max(l, k * b), min(h, k * b + n)      # in the stored dataset's index; a block
                src.append(slice(start - k * b, max(stop, start) - k * b))    # may hold less than blockSize
                dst.append(slice(start + s - o, max(stop, start) + s - o))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, bidx: list[int]) -> np.ndarray | None:
        """One decoded block in presented order, of the size its own header gives, or None when it was never
        written."""
        m = self._m
        key = "/".join(str(k) for k in reversed(bidx))      # N5 names a block by its grid position, x first
        if key in self._missing:
            return None
        if key in self._cache:
            self._cache[key] = self._cache.pop(key)     # most recently used last
            return self._cache[key]
        url = f"{m.url}/{key}"
        data = _body(self._io, url)
        if data is None:
            self._missing.add(key)
            return None
        rank = len(m.shape)
        if len(data) < 4 + 4 * rank:
            raise ValueError(f"{url}: {len(data)} bytes is shorter than an N5 block header of {rank} dimensions")
        mode, ndim = struct.unpack(">HH", data[:4])
        if mode != 0:
            raise ValueError(f"{url}: N5 block mode {mode} (1 = varlength, 2 = object) is not read, only mode 0")
        if ndim != rank:
            raise ValueError(f"{url}: block header has {ndim} dimensions, the dataset has {rank}")
        size = tuple(reversed(struct.unpack(f">{rank}I", data[4:4 + 4 * rank])))
        if any(n < 1 or n > b for n, b in zip(size, m.block)):
            raise ValueError(f"{url}: block header size {size[::-1]} does not fit blockSize {m.block[::-1]}")
        body = m.decode(data[4 + 4 * rank:])
        if len(body) != int(np.prod(size)) * m.stored.itemsize:
            raise ValueError(f"{url}: {len(body)} bytes decoded, a {m.stored.name} block of {size[::-1]} holds "
                             f"{int(np.prod(size)) * m.stored.itemsize}")
        # the first N5 dimension varies fastest, so in the reversed (presented) order the block is C order
        block = np.frombuffer(body, m.stored).reshape(size).astype(self.dtype, copy=False)
        self._cache[key] = block
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return block


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its `attributes.json` url."""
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


def _offered(url: str, attrs: dict) -> str:
    """What a group's attributes say about the datasets under it, for the error that refuses the group."""
    found = []
    scales = attrs.get("multiscales")
    for entry in (scales[0].get("datasets") or []) if isinstance(scales, list) and scales and \
            isinstance(scales[0], dict) else []:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            t = entry.get("transform") if isinstance(entry.get("transform"), dict) else {}
            found.append(f"{url}/{entry['path']} (scale {t.get('scale')}, translate {t.get('translate')}, "
                         f"axes {t.get('axes')}, units {t.get('units')})")
    if not found and isinstance(attrs.get("scales"), list):     # N5-viewer: the levels are s0, s1, ... in order
        found = [f"{url}/s{i} (downsampling {f})" for i, f in enumerate(attrs["scales"])]
    if not found:
        return "Bind the url of a dataset below it, the directory that holds 'dimensions' in its attributes.json."
    return "Its multiscale datasets, one of which to bind: " + "; ".join(found[:32])


def _listed(value: object, rank: int, flip: bool) -> list | None:
    """An attribute list with one entry per dimension, in presented order (`flip`: it is stored in N5 order)."""
    if not isinstance(value, list) or len(value) != rank:
        return None
    return value[::-1] if flip else list(value)


def _numbers(value: list | None) -> tuple[float, ...] | None:
    if value is None or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    return tuple(float(v) for v in value)


def _factors(units: list | None, rank: int) -> tuple[float, ...] | None:
    """Nanometres per unit for each dimension, None when a unit is absent or not a known length unit."""
    if units is None or len(units) != rank:
        return None
    per_nm = [NM_PER_UNIT.get(u.strip() if u.strip() in NM_PER_UNIT else u.strip().lower())
              if isinstance(u, str) else None for u in units]
    return None if any(f is None for f in per_nm) else tuple(per_nm)


def _scaled(values: tuple[float, ...] | None, per_nm: tuple[float, ...] | None) -> tuple[float, ...] | None:
    return None if values is None or per_nm is None else tuple(v * f for v, f in zip(values, per_nm))


def _placement(meta: _Meta, grid: _Meta) -> tuple[int, ...]:
    """Index on `grid` of `meta`'s voxel 0: (translate - grid translate) / scale, which must be whole voxels."""
    if len(meta.shape) != len(grid.shape):
        raise ValueError(f"{meta.url} has rank {len(meta.shape)}, params.grid {grid.url} has rank {len(grid.shape)}")
    for m in (meta, grid):
        if m.translate_nm is None or m.scale_nm is None or min(m.scale_nm) <= 0:
            raise ValueError(f"params.grid needs a 'transform' attribute with 'scale', 'translate' and 'units' (one "
                             f"entry per dimension, a length unit) on both datasets; {m.url} has scale "
                             f"{m.scale_nm} nm, translate {m.translate_nm} nm, and of 'transform' and "
                             f"'pixelResolution' the attributes {m.offered}")
    if any(abs(a - b) > 1e-6 * b for a, b in zip(meta.scale_nm, grid.scale_nm)):
        raise ValueError(f"{meta.url} has scale {meta.scale_nm} nm, params.grid {grid.url} has {grid.scale_nm} nm; "
                         "a dataset is only placed on a grid of its own voxel size (bind the grid's level of the "
                         "same scale)")
    shift = [(t - g) / s for t, g, s in zip(meta.translate_nm, grid.translate_nm, meta.scale_nm)]
    if any(abs(s - round(s)) > 1e-6 for s in shift):
        raise ValueError(f"{meta.url} translate {meta.translate_nm} nm is not a whole number of voxels from "
                         f"params.grid {grid.url} translate {grid.translate_nm} nm at scale {meta.scale_nm} nm")
    return tuple(int(round(s)) for s in shift)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"n5-http-i353 reads one dataset, got {len(src.urls)} urls")
    meta = _Meta(io, src.urls[0])
    rank = len(meta.shape)
    axes = src.params.get("axes")
    if axes is None:
        axes = meta.named or DEFAULT_AXES.get(rank)
        if axes is None:
            raise ValueError(f"{meta.url} has rank {rank}, presented as {meta.shape} (N5 dimensions "
                             f"{meta.shape[::-1]} reversed), and names no axes; set params.axes (one czyx letter "
                             "per dimension of the presented shape, with a reason in the binding)")
    if not isinstance(axes, str) or len(axes) != rank:
        raise ValueError(f"params.axes {axes!r} does not give one letter per dimension of the presented shape "
                         f"{meta.shape} (N5 dimensions {meta.shape[::-1]} reversed)")
    grid = src.params.get("grid")
    if grid is not None and not isinstance(grid, str):
        raise ValueError(f"params.grid must be the url of an N5 dataset, got {grid!r}")
    return _N5Array(io, meta, axes, _Meta(io, grid) if grid is not None else None)
