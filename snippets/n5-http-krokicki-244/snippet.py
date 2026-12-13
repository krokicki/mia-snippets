"""One dataset of an N5 container stored as plain objects under an HTTP(S) URL, read block by block.

The URL is the dataset's directory or its `attributes.json` (`dimensions`, `blockSize`, `dataType`, `compression`).
Block keys are derived from them, `<dataset>/<x>/<y>/<z>`, so a store with no directory index (a bucket over https)
works; a block object the server answers 404 for was never written and reads as 0. N5 counts its axes x, y, z; the
array is presented reversed, as zyx.

A block is a header (mode, rank, the block's own size) followed by its values, big-endian, x fastest and z slowest,
compressed as one stream. A read that needs the first planes of a block therefore needs only the start of the
object: it is asked for by range up to where those planes are expected to end, inflated as far as it came, and
continued from there when a later read goes deeper.

The voxel size is the N5 viewers' `pixelResolution` ({"dimensions": [x, y, z], "unit": ...}) times the dataset's
downsampling factors: both from the dataset's own attributes, or from the group above it (`pixelResolution` and
`scales`, one entry per dataset `s<N>`), which is where a multiscale container keeps them.
"""
import bz2
import json
import lzma
import re
import struct
import zlib
from io import BytesIO
from itertools import count
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "n5-http-krokicki-244"
META = "attributes.json"
CACHE_BYTES = 256 << 20     # blocks kept, each counted at its full decoded size, over all arrays this module has open
PIECE = 1 << 20             # `io` reads by range in pieces of 1 MiB: a block object is asked for up to such a boundary
SLACK = 1.1, 64 << 10       # asked for past the estimate of where a block's wanted planes end: a tenth and 64 KiB
LISTED = 16                 # datasets under a group that an error describes
DTYPES = ("uint8", "uint16", "uint32", "uint64", "int8", "int16", "int32", "int64", "float32", "float64")
NM_PER_UNIT = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "nanometre": 1.0, "nanometres": 1.0,
               "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
               "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3, "mm": 1e6, "millimeter": 1e6,
               "millimeters": 1e6, "angstrom": 0.1, "angstroms": 0.1, "å": 0.1}


class _Stored:
    """Uncompressed (`raw`) values, with the decompressors' interface."""
    eof = False

    def decompress(self, data: bytes) -> bytes:
        return data


# a decompressor that takes a stream piece by piece, per N5 compression type
STREAMS: dict[str, Callable[[], object]] = {
    "raw": _Stored,
    "gzip": lambda: zlib.decompressobj(47),     # a gzip member, or a zlib stream (`useZlib`): the header says which
    "bzip2": bz2.BZ2Decompressor,
    "xz": lzma.LZMADecompressor,
}
# codecs that take a block's bytes whole
WHOLE: dict[str, Callable[[bytes], bytes]] = {
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
}

_serial = count()                                   # one number per opened array: its keys in _cache
_cache: dict[tuple[int, str], "_Block"] = {}        # blocks of every open array, as far as decoded, oldest first


class _Meta:
    """`attributes.json` of one dataset and of the group above it. Sizes are kept in the order the array is
    presented in, the reverse of the file's."""

    def __init__(self, io: IO, url: str, axes: object):
        if "::" in url:
            raise ValueError(f"{url}: the url must be the plain http(s) url of an N5 dataset's directory or its "
                             f"{META}, not a member of an archive")
        self.url = _dataset_url(url)
        doc = _json(io, f"{self.url}/{META}")
        if doc is None:
            raise FileNotFoundError(f"{self.url}/{META} not found (HTTP 404): the url must be an N5 dataset's "
                                    f"directory or its {META}")
        if "dimensions" not in doc:
            raise ValueError(_no_dataset(io, self.url, doc))
        try:
            dims = [int(n) for n in doc["dimensions"]]
            block = [int(n) for n in doc["blockSize"]]
            data_type = doc["dataType"]
            compression = doc["compression"]
            kind = compression["type"] if isinstance(compression, dict) else compression
        except (KeyError, TypeError, ValueError) as e:
            raise ValueError(f"{self.url}/{META} is not an N5 dataset's ({type(e).__name__}: {e}): it needs "
                             "dimensions, blockSize, dataType and compression") from None
        if not dims or len(block) != len(dims) or min(dims) < 1 or min(block) < 1:
            raise ValueError(f"{self.url}: dimensions {dims} with blockSize {block}")
        if data_type not in DTYPES:
            raise ValueError(f"{self.url}: dataType {data_type!r} is not one of {', '.join(DTYPES)}")
        if kind not in STREAMS and kind not in WHOLE:
            raise ValueError(f"{self.url}: compression {kind!r} is not one of {', '.join([*STREAMS, *WHOLE])}")
        self.kind: str = kind
        self.shape = tuple(reversed(dims))
        self.block = tuple(reversed(block))
        self.stored = np.dtype(data_type).newbyteorder(">")     # N5 blocks are big-endian
        parent, _, name = self.url.rpartition("/")
        group = (_json(io, f"{parent}/{META}", absent=(403, 404)) or {}) if "://" in parent else {}
        stated = doc.get("axes", group.get("axes"))
        self.axes = _axes(axes, dims, stated, self.url)
        self.voxel_nm = _voxel_nm(doc, group, name, self.axes)


class _Block:
    """One block object, decoded from its start as far as reads have needed it."""

    def __init__(self, io: IO, url: str, meta: _Meta):
        self._io, self._url, self._m = io, url, meta
        self._pos = 0                           # stored bytes taken so far
        self._head = b""                        # the header's bytes until it is whole
        self._stream = STREAMS[meta.kind]() if meta.kind in STREAMS else None
        self._ended = False                     # the stream ended, or the object did
        self.size: tuple[int, ...] | None = None    # the block's own size in presented order, from its header
        self.values = np.empty(0, np.uint8)     # the block's bytes, all allocated; the first `filled` are decoded
        self.filled = 0

    def first(self, n: int) -> np.ndarray | None:
        """The block's first `n` entries along the slowest (first presented) axis, or all it has when it holds
        fewer; None when the store has no such object."""
        m = self._m
        size = self.size or m.block             # until the header says the block's own
        row = int(np.prod(size[1:])) * m.stored.itemsize
        want = min(n, size[0]) * row
        while not self._ended and (self.size is None or self.filled < want):
            fh = _open(self._io, self._url)
            if fh is None:
                return None
            with fh:
                length = fh.seek(0, 2)
                if self._stream is None:
                    end = length
                else:   # where the wanted values end, by the stored bytes a decoded one has taken so far
                    per = (self._pos / self.filled) if self.filled else length / (row * size[0])
                    end = self._pos + int((want - self.filled) * per * SLACK[0]) + SLACK[1]
                    end = min(length, -(-end // PIECE) * PIECE)
                fh.seek(self._pos)
                data = _read(self._io, self._url, fh, end - self._pos)
            self._pos += len(data)
            self._take(data, length)
            if self.size is not None:
                size = self.size
                row = int(np.prod(size[1:])) * m.stored.itemsize
                want = min(n, size[0]) * row
        if self.filled < want:
            raise ValueError(f"{self._url}: {self.filled} bytes decoded from its {self._pos}, a {m.stored.name} "
                             f"block of {list(self.size[::-1])} (x first) holds {len(self.values)}")
        return self.values[:want].view(m.stored).reshape(want // row, *self.size[1:])

    def _take(self, data: bytes, length: int) -> None:
        """Decode the next stored bytes; `length` is the object's."""
        m, rank = self._m, len(self._m.shape)
        if self.size is None:
            self._head += data
            if len(self._head) < 4 + 4 * rank:
                if self._pos >= length:
                    raise ValueError(f"{self._url}: {length} bytes are too few for an N5 block header")
                return
            mode, n = struct.unpack(">HH", self._head[:4])
            if mode != 0 or n != rank:
                raise ValueError(f"{self._url}: block header mode {mode} with {n} dimensions; this snippet reads "
                                 f"default-mode (0) blocks of a {rank}-dimensional dataset, not varlength or object "
                                 "blocks")
            size = tuple(reversed(struct.unpack(f">{rank}I", self._head[4:4 + 4 * rank])))
            if min(size) < 1 or any(s > b for s, b in zip(size, m.block)):
                raise ValueError(f"{self._url}: block of size {list(size[::-1])} (x first) in a dataset with blockSize "
                                 f"{list(m.block[::-1])}")
            self.size = size
            self.values = np.empty(int(np.prod(size)) * m.stored.itemsize, np.uint8)
            data, self._head = self._head[4 + 4 * rank:], b""
        if self._stream is None:
            values = WHOLE[m.kind](data)
        else:
            values = self._stream.decompress(data) if data else b""
        if self.filled + len(values) > len(self.values):
            raise ValueError(f"{self._url}: more than the {len(self.values)} bytes of a {m.stored.name} block of "
                             f"{list(self.size[::-1])} (x first) decoded")
        self.values[self.filled:self.filled + len(values)] = np.frombuffer(values, np.uint8)
        self.filled += len(values)
        self._ended = self._stream is None or self._stream.eof or self._pos >= length


class _N5Array:
    def __init__(self, io: IO, meta: _Meta):
        self._io, self._m = io, meta
        self._id = next(_serial)
        self.axes = meta.axes
        self.shape: tuple[int, ...] = meta.shape
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        size, block = dict(zip(self.axes, self.shape)), dict(zip(self.axes, meta.block))
        self.access = "plane" if all(block[a] >= size[a] for a in "yx") else "chunk"
        self._missing: set[str] = set()         # block keys the server answered 404 for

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
        """Voxels [lo, hi) of the array; where no block was written they are 0."""
        m = self._m
        out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
        spans = [range(l // b, (h - 1) // b + 1) for l, h, b in zip(lo, hi, m.block)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            grid = [s[i] for s, i in zip(spans, idx)]
            # how far into the block the box reaches along the slowest axis: the block is decoded that far
            block = self._block(grid, min(hi[0] - grid[0] * m.block[0], m.block[0]))
            if block is None:
                continue
            src, dst = [], []
            for k, b, n, l, h in zip(grid, m.block, block.shape, lo, hi):
                start, stop = max(l, k * b), min(h, k * b + n)      # a block may hold less than blockSize
                src.append(slice(start - k * b, max(start, stop) - k * b))
                dst.append(slice(start - l, max(start, stop) - l))
            out[tuple(dst)] = block[tuple(src)]
        return out

    def _block(self, grid: list[int], depth: int) -> np.ndarray | None:
        """The first `depth` entries along the slowest axis of the block at `grid` (presented order), of the size
        its own header gives, or None when the store holds no object for it."""
        key = "/".join(str(k) for k in reversed(grid))      # the file's order: x/y/z
        if key in self._missing:
            return None
        block = _cache.pop((self._id, key), None) or _Block(self._io, f"{self._m.url}/{key}", self._m)
        values = block.first(depth)
        if values is None:
            self._missing.add(key)
            return None
        _cache[self._id, key] = block                       # most recently used last
        while len(_cache) > 1 and sum(len(b.values) for b in _cache.values()) > CACHE_BYTES:
            del _cache[next(iter(_cache))]
        return values


def _dataset_url(url: str) -> str:
    """The dataset directory's url without a trailing slash, from the directory url or its attributes.json url."""
    url = url.rstrip("/")
    return url[:-len(META)].rstrip("/") if url.endswith("/" + META) else url


def _open(io: IO, url: str, absent: tuple[int, ...] = (404,)) -> BinaryIO | None:
    """The object as a file read by range, or None when the server answers with a status in `absent` (in an N5
    store, 404: this key was never written)."""
    try:
        try:
            return io.open(url)
        except NeedsFetch:      # no Content-Length: stage the object whole
            return BytesIO(io.fetch(url).read_bytes())
    except Exception as e:      # io raises its HTTP client's status error
        if getattr(getattr(e, "response", None), "status_code", None) in absent:
            return None
        raise


def _read(io: IO, url: str, fh: BinaryIO, n: int) -> bytes:
    """The next `n` bytes of `fh`; from the object staged whole when its server ignores Range."""
    try:
        return fh.read(n)
    except NeedsFetch:
        return io.fetch(url).read_bytes()[fh.tell():fh.tell() + n]


def _json(io: IO, url: str, absent: tuple[int, ...] = (404,)) -> dict | None:
    fh = _open(io, url, absent)
    if fh is None:
        return None
    with fh:
        data = _read(io, url, fh, fh.seek(0, 2) - fh.seek(0))
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _numbers(value: object, rank: int) -> list[float] | None:
    """`value` as `rank` positive numbers, or None when it is not that."""
    if isinstance(value, list) and len(value) == rank and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in value):
        return [float(v) for v in value]
    return None


def _resolution_nm(doc: dict, rank: int) -> list[float] | None:
    """`pixelResolution` ({"dimensions": [x, y, z], "unit": ...}) in nm, in the file's order; None without one
    this snippet can read (no unit, a unit it does not know, another number of dimensions)."""
    res = doc.get("pixelResolution")
    if not isinstance(res, dict):
        return None
    dims, unit = _numbers(res.get("dimensions"), rank), NM_PER_UNIT.get(str(res.get("unit")).strip().lower())
    return None if dims is None or unit is None else [d * unit for d in dims]


def _voxel_nm(doc: dict, group: dict, name: str, axes: str) -> dict[str, float] | None:
    """The dataset's voxel size per spatial axis: its own `pixelResolution` times its `downsamplingFactors` (1
    without them), or the group's `pixelResolution` times the dataset's factors, which are its own
    `downsamplingFactors` or the entry of the group's `scales` that a dataset named `s<N>` has. None when neither
    says, or when the group has a resolution and nothing says which of its scales this dataset is."""
    rank = len(axes)
    factors = _numbers(doc.get("downsamplingFactors"), rank)
    res = _resolution_nm(doc, rank)
    if res is None:
        res = _resolution_nm(group, rank)
        scales, level = group.get("scales"), re.fullmatch(r"s(\d+)", name)
        if factors is None and isinstance(scales, list) and level and int(level[1]) < len(scales):
            factors = _numbers(scales[int(level[1])], rank)
        if factors is None:
            return None
    if res is None:
        return None
    nm = [r * f for r, f in zip(res, factors or [1.0] * rank)]
    return {a: v for a, v in zip(axes, reversed(nm)) if a != "c"}


def _axes(value: object, dims: list[int], stated: object, url: str) -> str:
    """One czyx letter per dimension in presented order (the file's reversed): params.axes, else the names the file
    states (`axes`, on the dataset or its group), else yx or zyx by rank."""
    rank = len(dims)

    def fits(v: object) -> bool:
        return (isinstance(v, str) and len(v) == rank and len(set(v)) == rank and set(v) <= set("czyx")
                and {"y", "x"} <= set(v))

    default = "zyx"[-rank:] if rank in (2, 3) else None
    if isinstance(stated, list) and len(stated) == rank and all(isinstance(s, str) for s in stated):
        named = "".join(s.strip().lower() for s in reversed(stated))    # a name that is no czyx letter: no default
        default = named if fits(named) else None
    else:
        stated = None                                                   # not names for these dimensions
    offers = (f"one letter of 'czyx' per dimension in the order the array is presented in, the file's reversed "
              f"(N5 counts x first), each at most once, with y and x; {url} has dimensions {dims} as stored"
              + (f", which its attributes name {stated!r}" if stated is not None else "")
              + (f"; the default is {default!r}" if default else "; there is no default for it"))
    if value is None:
        if default is None:
            raise ValueError(f"params.axes is needed: {offers}")
        return default
    if not fits(value):
        raise ValueError(f"params.axes {value!r} does not fit: {offers}")
    return value


def _no_dataset(io: IO, url: str, doc: dict) -> str:
    """Why the group at `url` cannot be opened, with the datasets under it: those its `scales` promise (`s<N>`) and
    those a directory index names, where the server has one."""
    names = [f"s{i}" for i in range(len(doc["scales"]))] if isinstance(doc.get("scales"), list) else []
    try:
        names += [n.rstrip("/") for n in io.list(url + "/") if n.endswith("/") and n.rstrip("/") not in names]
    except (HostNotAllowed, BudgetExceeded):
        raise
    except Exception:           # no directory index at this url: the usual case for a bucket
        pass
    found = []
    for name in names[:LISTED]:
        child = _json(io, f"{url}/{name}/{META}", absent=(403, 404))
        if child is None:
            continue
        if "dimensions" not in child:
            found.append(f"{url}/{name}/{META} (a group)")
            continue
        dims = child["dimensions"]
        line = f"{url}/{name}/{META} ({child.get('dataType')}, dimensions {dims} as stored"
        if isinstance(dims, list) and len(dims) in (2, 3):
            nm = _voxel_nm(child, doc, name, "zyx"[-len(dims):])
            line += f", presented {'zyx'[-len(dims):]} {dims[::-1]}" + (f", voxel size {nm} nm" if nm else "")
        found.append(line + ")")
    more = f", and {len(names) - LISTED} more not looked at" if len(names) > LISTED else ""
    return (f"{url}/{META} is an N5 group, not a dataset: it has no `dimensions` (its keys: "
            f"{', '.join(sorted(doc)) or 'none'}). The url must be a dataset's directory or its {META}. Under it: "
            f"{'; '.join(found) or 'nothing found (the group names no `scales` and the server lists no directory)'}"
            f"{more}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    return _N5Array(io, _Meta(io, src.urls[0], src.params.get("axes")))
