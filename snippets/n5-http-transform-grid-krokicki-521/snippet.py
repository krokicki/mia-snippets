"""One dataset of an N5 container stored as plain objects under an HTTP(S) URL, read block by block, and
optionally presented on the voxel grid of another dataset (`params.grid`).

The URL is the dataset's directory or its `attributes.json` (`dimensions`, `blockSize`, `dataType`, `compression`).
Block keys are derived from them, `<dataset>/<x>/<y>/<z>`, so a store with no directory index (a bucket over https)
works; a block object the server answers 404 for was never written and reads as 0. N5 counts its axes x, y, z; the
array is presented reversed, as zyx.

Where a dataset lies is what the COSEM/CellMap N5 containers write as `transform`: {"axes": ["z", "y", "x"],
"scale": [...], "translate": [...], "units": ["nm", ...]}, on the dataset or, per `path`, in the `multiscales` of the
group above it. Voxel i of an axis lies at scale * i + translate. With `grid`, the array has the grid dataset's
shape, its voxel 0 sits at index (translate - grid translate) / scale, and everything outside its own extent is 0:
a label that is an offset block of its raw then pairs with it shape for shape.

A block is a header (mode, rank, the block's own size) followed by its values, big-endian, x fastest and z slowest,
compressed as one stream. A read that needs the first planes of a block therefore needs only the start of the
object: it is asked for by range up to where those planes are expected to end, inflated as far as it came, and
continued from there when a later read goes deeper (blosc and zstd blocks are taken whole).

The voxel size is the `transform`'s scale; without one, the N5 viewers' `pixelResolution` ({"dimensions": [x, y, z],
"unit": ...}) times the dataset's downsampling factors, from the dataset or from the group above it.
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

NAME = "n5-http-transform-grid-krokicki-521"
META = "attributes.json"
CACHE_BYTES = 256 << 20     # blocks kept, each counted at its full decoded size, over all arrays this module has open
PIECE = 1 << 20             # `io` reads by range in pieces of 1 MiB: a block object is asked for up to such a boundary
SLACK = 1.1, 64 << 10       # asked for past the estimate of where a block's wanted planes end: a tenth and 64 KiB
LISTED = 16                 # datasets under a group, and levels of a multiscale group, that an error describes
PLANE_BLOCKS = 128          # `plane` access: one stored y-x plane lies in at most this many block objects ...
PLANE_BYTES = 256 << 20     # ... which all fit in the cache, and one presented plane is at most this large
SAME_SCALE = 1e-6           # two scales are the same when they differ by less than this part of the grid's
WHOLE_VOXEL = 1e-4          # a shift is a whole number of voxels when it is this near to one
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

    def __init__(self, io: IO, url: str, what: str = "the url"):
        if "::" in url:
            raise ValueError(f"{url}: {what} must be the plain http(s) url of an N5 dataset's directory or its "
                             f"{META}, not a member of an archive")
        self.url = _dataset_url(url)
        doc = _json(io, f"{self.url}/{META}")
        if doc is None:
            above = self.url.rpartition("/")[0]
            group = _json(io, f"{above}/{META}", absent=(403, 404)) if "://" in above else None
            raise FileNotFoundError(f"{self.url}/{META} not found (HTTP 404): {what} must be an N5 dataset's "
                                    f"directory or its {META}"
                                    + (f". {_no_dataset(io, above, group, what)}"
                                       if group is not None and "dimensions" not in group else ""))
        if "dimensions" not in doc:
            raise ValueError(_no_dataset(io, self.url, doc, what))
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
        self.axes = _axes(dims, doc.get("axes", group.get("axes")), self.url)
        self.parent, self.name, self.doc, self.group = parent, name, doc, group
        # where the dataset lies: (scale, translate) in nm per axis, from its `transform` or the group's for it
        self.place = _place(doc.get("transform", dict(_multiscale(group)).get(name)), self.axes)
        self.voxel_nm: dict[str, float] | None = (dict(self.place[0]) if self.place
                                                  else _voxel_nm(doc, group, name, self.axes))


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
    """The dataset `meta`, or, with `grid`, the same voxels on the grid dataset's extent: 0 outside its own."""

    def __init__(self, io: IO, meta: _Meta, grid: _Meta | None = None):
        self._io, self._m = io, meta
        self._id = next(_serial)
        self.axes = meta.axes
        # the index of the dataset's voxel 0 in the presented array, per axis
        self._shift: tuple[int, ...] = _shift(meta, grid) if grid is not None else (0,) * len(meta.shape)
        self.shape: tuple[int, ...] = grid.shape if grid is not None else meta.shape
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        size, block = dict(zip(self.axes, meta.shape)), dict(zip(self.axes, meta.block))
        shown = dict(zip(self.axes, self.shape))
        blocks = -(-size["y"] // block["y"]) * -(-size["x"] // block["x"])      # under one stored y-x plane
        held = blocks * int(np.prod(meta.block)) * self.dtype.itemsize
        self.access = ("plane" if blocks <= PLANE_BLOCKS and held <= CACHE_BYTES
                       and shown["y"] * shown["x"] * self.dtype.itemsize <= PLANE_BYTES else "chunk")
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
            out = np.zeros([h - l for l, h in zip(lo, hi)], self.dtype)
            # the part of [lo, hi) that the dataset holds, in its own indices; the rest stays 0 and costs nothing
            own = [(max(l - d, 0), min(h - d, n)) for l, h, d, n in zip(lo, hi, self._shift, self._m.shape)]
            if all(a < b for a, b in own):
                at = tuple(slice(a + d - l, b + d - l) for (a, b), d, l in zip(own, self._shift, lo))
                out[at] = self._box([a for a, _ in own], [b for _, b in own])
            for i, p in enumerate(picks):
                if p.step != 1:
                    out = np.take(out, np.asarray(p) - lo[i], axis=i)
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sels)]

    def _box(self, lo: list[int], hi: list[int]) -> np.ndarray:
        """Voxels [lo, hi) of the stored dataset; where no block was written they are 0."""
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


def _axes(dims: list[int], stated: object, url: str) -> str:
    """The presented axes, the file's reversed: zyx for dimensions x, y, z and yx for x, y. Anything else, by rank or
    by the names the file states (`axes`, on the dataset or its group), is not read here."""
    rank = len(dims)
    names = ([s.strip().lower() for s in stated]
             if isinstance(stated, list) and all(isinstance(s, str) for s in stated) else None)
    if rank not in (2, 3) or (names is not None and names != list("xyz"[:rank])):
        raise ValueError(f"{url}: dimensions {dims} as stored"
                         + (f", which its attributes name {stated!r}" if names is not None else "")
                         + f": {NAME} reads datasets whose dimensions are x, y or x, y, z and presents them as yx or "
                         "zyx. n5-http-krokicki-244 reads other dimensions with its `axes` param, without `grid`")
    return "zyx"[-rank:]


def _multiscale(group: dict) -> list[tuple[str, object]]:
    """(path, transform) of each dataset the group's first `multiscales` entry names."""
    scales = group.get("multiscales")
    first = scales[0] if isinstance(scales, list) and scales and isinstance(scales[0], dict) else {}
    found = first.get("datasets") if isinstance(first.get("datasets"), list) else []
    return [(d["path"].strip("/"), d.get("transform")) for d in found
            if isinstance(d, dict) and isinstance(d.get("path"), str)]


def _place(transform: object, axes: str) -> tuple[dict[str, float], dict[str, float]] | None:
    """(scale, translate) in nm per axis of a COSEM `transform`: {"axes": [names], "scale": [...], "translate":
    [...], "units": [...]}, each list in the order of its `axes`; no `translate` is 0. None when it is not that:
    other axes than the dataset's, a scale that is not positive, a unit this snippet does not know."""
    if not isinstance(transform, dict):
        return None
    names, units, rank = transform.get("axes"), transform.get("units"), len(axes)
    if not (isinstance(names, list) and isinstance(units, list) and len(names) == len(units) == rank
            and all(isinstance(v, str) for v in names + units)):
        return None
    names = [v.strip().lower() for v in names]
    per = [NM_PER_UNIT.get(u.strip().lower()) for u in units]
    scale = _numbers(transform.get("scale"), rank)
    shift = transform.get("translate", [0.0] * rank)
    if sorted(names) != sorted(axes) or scale is None or None in per or not (
            isinstance(shift, list) and len(shift) == rank
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in shift)):
        return None
    at = {a: names.index(a) for a in axes}
    return ({a: scale[i] * per[i] for a, i in at.items()}, {a: float(shift[i]) * per[i] for a, i in at.items()})


def _levels(m: _Meta) -> str:
    """The scale and translate of every dataset the group above `m` names in its `multiscales`, or of `m` alone."""
    rows = [(path, _place(t, m.axes)) for path, t in _multiscale(m.group)] or [(m.name, m.place)]
    told = [f"{path}: " + (f"scale {[p[0][a] for a in m.axes]}, translate {[p[1][a] for a in m.axes]}" if p
                           else "no transform read") for path, p in rows[:LISTED]]
    more = f"; and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"datasets of {m.parent} (nm, in the order {', '.join(m.axes)}): {'; '.join(told)}{more}"


def _shift(m: _Meta, grid: _Meta) -> tuple[int, ...]:
    """The index on `grid` of voxel 0 of `m`, per axis: (translate - grid translate) / scale, from both datasets'
    `transform`. Raises unless they have the same axes and scale, the shift is a whole number of voxels and a part
    of `m` lies on the grid."""
    for which, d in (("the url", m), ("params.grid", grid)):
        if d.place is None:
            stated = d.doc.get("transform", dict(_multiscale(d.group)).get(d.name))
            raise ValueError(
                f"params.grid needs where both datasets lie, and {which} {d.url} states none this snippet reads: "
                + (f"its transform is {json.dumps(stated)[:300]}" if stated is not None else
                   f"it has no `transform` (keys of its {META}: {', '.join(sorted(d.doc)) or 'none'}; of the "
                   f"group's above it: {', '.join(sorted(d.group)) or 'none'})")
                + f". Read is a `transform` on the dataset, or for its path in the group's `multiscales`, with axes "
                f"{', '.join(d.axes)}, scale, translate and units (nm, um, mm, angstrom). Without `grid` the dataset "
                "opens at its own extent")
    if m.axes != grid.axes:
        raise ValueError(f"params.grid: {m.url} has axes {m.axes} and {grid.url} has {grid.axes}")
    (scale, at), (grid_scale, grid_at) = m.place, grid.place
    offers = (f"Bind the dataset whose scale is the grid's, on a grid it is a whole number of voxels from; "
              f"{_levels(m)}. params.grid: {_levels(grid)}")
    shift = []
    for a in m.axes:
        if abs(scale[a] - grid_scale[a]) > SAME_SCALE * grid_scale[a]:
            raise ValueError(f"{m.url} has scale {scale[a]:g} nm along {a}, params.grid {grid.url} has "
                             f"{grid_scale[a]:g}: a dataset is not resampled onto a grid. {offers}")
        voxels = (at[a] - grid_at[a]) / scale[a]
        if abs(voxels - round(voxels)) > WHOLE_VOXEL:
            raise ValueError(f"{m.url} lies {voxels:g} voxels from params.grid {grid.url} along {a} (translate "
                             f"{at[a]:g} nm against {grid_at[a]:g} at scale {scale[a]:g}), not a whole number: a "
                             f"dataset is not resampled onto a grid. {offers}")
        shift.append(round(voxels))
    if any(d + n <= 0 or d >= g for d, n, g in zip(shift, m.shape, grid.shape)):
        raise ValueError(f"{m.url}, {m.axes} {list(m.shape)}, has its voxel 0 at index {shift} of params.grid "
                         f"{grid.url}, {grid.axes} {list(grid.shape)}: no part of it lies on that grid. {offers}")
    return tuple(shift)


def _no_dataset(io: IO, url: str, doc: dict, what: str) -> str:
    """Why the group at `url` cannot be opened, with the datasets under it: those its `multiscales` name, those its
    `scales` promise (`s<N>`) and those a directory index names, where the server has one."""
    names = [path for path, _ in _multiscale(doc)]
    names += [f"s{i}" for i in range(len(doc["scales"])) if f"s{i}" not in names] if isinstance(
        doc.get("scales"), list) else []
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
            axes = "zyx"[-len(dims):]
            place = _place(child.get("transform", dict(_multiscale(doc)).get(name)), axes)
            nm = place[0] if place else _voxel_nm(child, doc, name, axes)
            line += f", presented {axes} {dims[::-1]}" + (f", voxel size {nm} nm" if nm else "") + (
                f", translate {place[1]} nm" if place else "")
        found.append(line + ")")
    more = f", and {len(names) - LISTED} more not looked at" if len(names) > LISTED else ""
    under = "; ".join(found) or ("nothing found (the group names no `multiscales` or `scales` and the server lists "
                                 "no directory)")
    return (f"{url}/{META} is an N5 group, not a dataset: it has no `dimensions` (its keys: "
            f"{', '.join(sorted(doc)) or 'none'}), and {what} must be a dataset's directory or its {META}. Under it: "
            f"{under}{more}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one N5 dataset, got {len(src.urls)} urls")
    grid = src.params.get("grid")
    if grid is not None and not (isinstance(grid, str) and grid.strip()):
        raise ValueError(f"params.grid {grid!r} does not fit: it is the url of the N5 dataset whose grid this one is "
                         f"presented on (its directory or its {META}), normally the raw dataset a label pairs with")
    meta = _Meta(io, src.urls[0])
    return _N5Array(io, meta, _Meta(io, grid.strip(), "params.grid") if grid is not None else None)
