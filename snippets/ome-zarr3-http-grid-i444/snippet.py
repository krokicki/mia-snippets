"""One resolution level of an OME-Zarr 0.5 image (NGFF multiscales on Zarr v3) at a plain HTTP(S) URL, or one level
of each of several such images as one array, presented on the voxel grid of a level of another OME-Zarr image, which
may be on Zarr v3 (OME-Zarr 0.5) or on Zarr v2 (OME-Zarr 0.4).

Each URL is an image group (`<image>`) or its `zarr.json` object. The group's `attributes.ome.multiscales` names
the level arrays, their axes and where each level's voxels lie (`scale` and `translation`). With `params.grid`, the
url of another image (normally the raw a label pairs with) or of one of its level arrays, the array has that
level's spatial shape: voxel 0 of each image sits at index (translation - grid translation) / scale, and every
voxel outside the images reads as `fill_value`. Labels that are offset crops of one raw then pair with it shape for
shape, and several crops that do not overlap are one label array. Of the grid only the multiscales and the level's
shape are read: a Zarr v2 grid from its group's `.zattrs` and the level's `.zarray`, a Zarr v3 grid from the two
`zarr.json`. The level read of each url is the one that has the grid's voxel size (crops annotated on a finer grid
than their raw keep that as their first level and the raw's as a later one), the first level when there is no
grid, or the one `params.level` names for every url. The level's own `zarr.json` says how it is stored: a regular
chunk grid whose chunks are one object each, or shards (`sharding_indexed`), of which only the index and the inner
chunks under the region asked for are read, by range. Chunk keys are derived from the metadata, so a store with no
directory index (an S3 bucket over https) works; a chunk object the server answers 404 for, and an inner chunk its
shard's index marks as missing, were never written and read as `fill_value`.
"""
import json
import zlib
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr3-http-grid-i444"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
CACHE_BYTES = 256 << 20                          # decoded (inner) chunks kept per array (most recently used)
PLANE_UNITS = 256                                # access is "plane" when one presented y-x plane lies in at most this
PLANE_BYTES = 256 << 20                          # many (inner) chunks, and is itself at most this many bytes
WHOLE = 1e-4                                     # a shift this close to a whole number of voxels is whole
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself
MISSING = 2 ** 64 - 1                            # offset and length of an inner chunk a shard does not hold
V3, V2 = "OME-Zarr 0.5 on Zarr v3", "OME-Zarr on Zarr v2"     # what holds an image's metadata
T = TypeVar("T")
Transform = tuple[tuple[float, ...], tuple[float, ...]]     # (scale, translation) per stored axis


def _crc_table() -> list[int]:
    table = []
    for n in range(256):
        for _ in range(8):
            n = (n >> 1) ^ 0x82F63B78 if n & 1 else n >> 1
        table.append(n)
    return table


CRC_TABLE = _crc_table()


def _crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli), which Zarr v3's `crc32c` codec appends; no allowed dependency computes it in the
    harness environment."""
    crc = 0xFFFFFFFF
    for b in data:
        crc = CRC_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _checked(data: bytes, where: str) -> bytes:
    """`data` without the little-endian CRC-32C of its 4 last bytes, which must be that of the rest."""
    if len(data) < 4 or _crc32c(data[:-4]) != int.from_bytes(data[-4:], "little"):
        raise ValueError(f"{where}: the crc32c checksum does not match its bytes")
    return data[:-4]


def _named(codec: object, where: str) -> tuple[str, dict]:
    """(name, configuration) of one entry of a `codecs` list: an object, or (Zarr 3.1) the bare name."""
    if isinstance(codec, str):
        return codec, {}
    if not isinstance(codec, dict) or not isinstance(codec.get("name"), str):
        raise ValueError(f"{where}: codec {codec!r} is not an object with a name")
    conf = codec.get("configuration")
    return codec["name"], conf if isinstance(conf, dict) else {}


class _Chain:
    """A codec chain that makes one chunk's bytes without sharding: any `transpose`s, `bytes`, then any of `blosc`,
    `gzip`, `zstd` and `crc32c`."""

    def __init__(self, codecs: object, dtype: np.dtype, rank: int, where: str):
        self._orders: list[list[int]] = []                      # the transposes, in encoding order
        self._unpack: list[Callable[[bytes, str], bytes]] = []  # (bytes, whose they are) -> bytes, decoding order
        stored: np.dtype | None = None
        for codec in codecs if isinstance(codecs, list) else []:
            name, conf = _named(codec, where)
            if name == "transpose" and stored is None:
                order = conf.get("order")
                if not isinstance(order, list) or sorted(order) != list(range(rank)):
                    raise ValueError(f"{where}: transpose order {order!r} is not a permutation of {rank} axes")
                self._orders.append(order)
            elif name == "bytes" and stored is None:
                endian = conf.get("endian", "little")
                if endian not in ("little", "big"):
                    raise ValueError(f"{where}: bytes codec endian {endian!r}")
                stored = dtype.newbyteorder("<" if endian == "little" else ">")
            elif name == "blosc" and stored is not None:
                self._unpack.insert(0, lambda b, _: bytes(imagecodecs.blosc_decode(b)))
            elif name == "zstd" and stored is not None:
                self._unpack.insert(0, lambda b, _: bytes(imagecodecs.zstd_decode(b)))
            elif name == "gzip" and stored is not None:
                self._unpack.insert(0, lambda b, _: zlib.decompress(b, 31))
            elif name == "crc32c" and stored is not None:
                self._unpack.insert(0, _checked)
            else:
                raise ValueError(f"{where}: codec {name!r} is not read here, or not at this place of {codecs!r}: "
                                 "this snippet reads [transpose ...] bytes [blosc | gzip | zstd | crc32c ...], "
                                 "alone or as the inner codecs of one sharding_indexed")
        if stored is None:
            raise ValueError(f"{where}: codecs {codecs!r} have no bytes codec")
        self._stored = stored

    def decode(self, data: bytes, shape: tuple[int, ...], where: str) -> np.ndarray:
        """The chunk of `shape` (always whole, as Zarr v3 stores it) in the native byte order."""
        for unpack in self._unpack:
            data = unpack(data, where)
        if len(data) != int(np.prod(shape)) * self._stored.itemsize:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {self._stored} chunk of {shape} holds "
                             f"{int(np.prod(shape)) * self._stored.itemsize}")
        for order in self._orders:                              # the shape as the bytes codec saw it
            shape = tuple(shape[i] for i in order)
        chunk = np.frombuffer(data, self._stored).reshape(shape)
        for order in reversed(self._orders):
            chunk = chunk.transpose(np.argsort(order))
        return chunk.astype(self._stored.newbyteorder("="), copy=False)


class _Storage:
    """How a level array's `zarr.json` says it is stored: dtype, fill value, chunk grid, chunk keys and codecs."""

    def __init__(self, meta: dict, url: str, shape: tuple[int, ...]):
        self.url = url
        if meta.get("data_type") not in DTYPES:
            raise ValueError(f"{url}: data_type {meta.get('data_type')!r} is not one of {', '.join(DTYPES)}")
        self.dtype = np.dtype(meta["data_type"])
        rank = len(shape)
        grid = meta.get("chunk_grid") if isinstance(meta.get("chunk_grid"), dict) else {}
        if grid.get("name") != "regular":
            raise ValueError(f"{url}: chunk_grid {meta.get('chunk_grid')!r} is not a regular grid")
        self.chunks = _ints((grid.get("configuration") or {}).get("chunk_shape"))
        if len(self.chunks) != rank or min(self.chunks) < 1:
            raise ValueError(f"{url}: shape {shape} with chunk_shape {self.chunks}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{url}: storage_transformers {meta['storage_transformers']!r} are not supported")
        encoding = meta.get("chunk_key_encoding") if isinstance(meta.get("chunk_key_encoding"), dict) else {}
        kind = encoding.get("name", "default")
        if kind not in ("default", "v2"):
            raise ValueError(f"{url}: chunk_key_encoding {meta.get('chunk_key_encoding')!r} is not default or v2")
        separator = (encoding.get("configuration") or {}).get("separator", "/" if kind == "default" else ".")
        if separator not in ("/", "."):
            raise ValueError(f"{url}: chunk key separator {separator!r}")
        self._prefix, self._separator = ["c"] if kind == "default" else [], separator
        self.fill = _fill(meta.get("fill_value"), self.dtype, url)

        codecs = meta.get("codecs")
        outer = [_named(c, url) for c in codecs] if isinstance(codecs, list) else []
        self.sharded = any(name == "sharding_indexed" for name, _ in outer)
        if not self.sharded:
            self.unit = self.chunks                 # what one read decodes: a chunk, or a shard's inner chunk
            self.chain = _Chain(codecs, self.dtype, rank, url)
            return
        if len(outer) != 1:
            raise ValueError(f"{url}: sharding_indexed with other codecs around it ({[n for n, _ in outer]}) is "
                             "not read; this snippet reads a sharding_indexed that is the array's only codec")
        conf = outer[0][1]
        self.unit = _ints(conf.get("chunk_shape"))
        if len(self.unit) != rank or min(self.unit) < 1 or any(c % u for c, u in zip(self.chunks, self.unit)):
            raise ValueError(f"{url}: inner chunk_shape {self.unit} does not divide the shards' {self.chunks}")
        self.per_shard = tuple(c // u for c, u in zip(self.chunks, self.unit))
        self.chain = _Chain(conf.get("codecs"), self.dtype, rank, url)
        listed = conf.get("index_codecs")
        index = [_named(c, url) for c in listed] if isinstance(listed, list) else []
        if [name for name, _ in index] not in (["bytes"], ["bytes", "crc32c"]):
            raise ValueError(f"{url}: index_codecs {listed!r} are not [bytes] or [bytes, crc32c]")
        endian = index[0][1].get("endian", "little")
        if endian not in ("little", "big"):
            raise ValueError(f"{url}: index bytes codec endian {endian!r}")
        self.index_dtype = np.dtype("<u8" if endian == "little" else ">u8")
        self.index_crc = len(index) == 2
        self.index_bytes = 16 * int(np.prod(self.per_shard)) + 4 * self.index_crc
        if conf.get("index_location", "end") not in ("start", "end"):
            raise ValueError(f"{url}: index_location {conf.get('index_location')!r}")
        self.index_at_end = conf.get("index_location", "end") == "end"

    def key(self, cidx: tuple[int, ...]) -> str:
        """The url of the chunk (or shard) object at grid position `cidx`."""
        return f"{self.url}/" + self._separator.join(self._prefix + [str(k) for k in cidx])


class _Image:
    """One OME-Zarr image, as its group's multiscales describe it: the axes, each axis's unit, and every level's
    path, scale and translation (voxel i of an axis lies at scale * i + translation). `kind` says which metadata
    documents hold it: an OME-Zarr 0.5 group on Zarr v3 (`zarr.json`), or, for a grid, an OME-Zarr group on Zarr v2
    (`.zattrs`, with a `.zarray` per level)."""

    def __init__(self, group: str, kind: str, axes: str, units: list[str | None],
                 levels: list[tuple[str, Transform | None]], ome: dict):
        self.group, self.kind, self.axes, self.units, self.levels, self.ome = group, kind, axes, units, levels, ome

    def geometry(self, number: int, axis: str) -> tuple[float, float, str | None] | None:
        """(scale, translation, unit) of a stored axis at level `number`, in nm when its unit is one this snippet
        knows (the unit is then 'nanometer'), else in the file's own unit; None when the level has no usable
        scale."""
        transform = self.levels[number][1]
        if transform is None:
            return None
        i = self.axes.index(axis)
        unit = self.units[i]
        factor = NM_PER_UNIT.get(str(unit))
        if factor is None:
            return transform[0][i], transform[1][i], unit
        return transform[0][i] * factor, transform[1][i] * factor, "nanometer"

    def describe_levels(self) -> str:
        """The levels of the image, each with its scale and translation in storage order of the axes."""
        said = [f"{i}: path {path!r}, scale {list(t[0])}, translation {list(t[1])}" if t
                else f"{i}: path {path!r}, no scale" for i, (path, t) in enumerate(self.levels[:100])]
        return (f"levels of {self.group} ({self.kind}, axes {self.axes}, units "
                f"{sorted({str(u) for u in self.units})}): " + "; ".join(said))


class _Level:
    """One level array of an image: its url, its index among the image's levels and its shape. `storage` is None
    for a level that is only a grid: its voxels are never read here."""

    def __init__(self, url: str, image: _Image, number: int, shape: tuple[int, ...], storage: _Storage | None):
        self.url, self.image, self.number, self.shape, self.storage = url, image, number, shape, storage
        self.group, self.axes, self.units, self.ome = image.group, image.axes, image.units, image.ome
        self.transform = image.levels[number][1]

    def geometry(self, axis: str) -> tuple[float, float, str | None] | None:
        return self.image.geometry(self.number, axis)

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None when a spatial axis has no scale or no known length unit."""
        found = {a: self.geometry(a) for a in self.axes if a in "zyx"}
        if any(g is None or g[2] != "nanometer" or g[0] <= 0 for g in found.values()):
            return None
        return {a: g[0] for a, g in found.items() if g is not None}

    def describe_levels(self) -> str:
        return self.image.describe_levels()


class _Part:
    """The voxels of one stored level, read by box; decoded units go into a cache shared by the array's parts."""

    def __init__(self, io: IO, level: _Level, number: int, cache: dict[tuple[int, tuple[int, ...]], np.ndarray]):
        if level.storage is None:
            raise ValueError(f"{level.url} was opened as a grid only")
        self._io, self._s, self._number, self._cache = io, level.storage, number, cache
        self.level = level
        self._indexes: dict[tuple[int, ...], np.ndarray | None] = {}    # shard -> its index, None: no such object
        self._absent: set[tuple[int, ...]] = set()                      # units that were never written

    def read_into(self, out: np.ndarray, lo: list[int], hi: list[int]) -> None:
        """Write voxels [lo, hi) of the stored array into `out`, which has that shape and holds fill_value: what
        was never written stays as it is."""
        unit_shape = self._s.unit
        spans = [range(l // u, (h - 1) // u + 1) for l, h, u in zip(lo, hi, unit_shape)]
        for idx in np.ndindex(*[len(s) for s in spans]):
            uidx = tuple(s[i] for s, i in zip(spans, idx))
            unit = self._unit(uidx)
            if unit is None:
                continue
            src, dst = [], []
            for k, u, l, h in zip(uidx, unit_shape, lo, hi):
                start, stop = max(l, k * u), min(h, (k + 1) * u)
                src.append(slice(start - k * u, stop - k * u))
                dst.append(slice(start - l, stop - l))
            out[tuple(dst)] = unit[tuple(src)]

    def _unit(self, uidx: tuple[int, ...]) -> np.ndarray | None:
        """The decoded chunk (unsharded) or inner chunk (sharded) at position `uidx` of the grid of such units, or
        None when it was never written."""
        if uidx in self._absent:
            return None
        key, cache = (self._number, uidx), self._cache
        if key in cache:
            cache[key] = cache.pop(key)                     # most recently used last
            return cache[key]
        data, where = self._stored(uidx)
        if data is None:
            self._absent.add(uidx)
            return None
        unit = self._s.chain.decode(data, self._s.unit, where)
        cache[key] = unit
        while len(cache) > 1 and sum(c.nbytes for c in cache.values()) > CACHE_BYTES:
            del cache[next(iter(cache))]
        return unit

    def _stored(self, uidx: tuple[int, ...]) -> tuple[bytes | None, str]:
        """(the encoded bytes of unit `uidx` or None when the store does not hold it, what to call it in an error)."""
        s = self._s
        if not s.sharded:
            url = s.key(uidx)
            return _read(self._io, url, lambda fh: fh.read()), url
        shard = tuple(k // p for k, p in zip(uidx, s.per_shard))
        inner = tuple(k % p for k, p in zip(uidx, s.per_shard))
        url = s.key(shard)
        if shard not in self._indexes:
            self._indexes[shard] = _read(self._io, url, lambda fh: _shard_index(fh, s, url))
        index = self._indexes[shard]
        if index is None:                                   # no shard object: none of its inner chunks was written
            return None, url
        offset, count = (int(v) for v in index[inner])
        if offset == MISSING and count == MISSING:
            return None, url
        where = f"{url} inner chunk {list(inner)} (bytes {offset}-{offset + count - 1})"
        data = _read(self._io, url, lambda fh: _range(fh, offset, count, where))
        if data is None:
            raise ValueError(f"{where}: the shard answered 404 after its index was read")
        return data, where


class _GridArray:
    """The parts (stored levels) as one array. Per stored axis it has a length and each part an index where its
    voxel 0 sits: the parts' own shape and 0 without a grid, the grid level's shape and the parts' placement on
    it with one."""

    def __init__(self, io: IO, levels: list[_Level], pins: dict[str, int], grid: _Level | None):
        first = levels[0]
        store = [lv.storage for lv in levels if lv.storage is not None]
        self._stored_axes = first.axes
        self._pins = pins                           # stored axis -> its one index
        self.axes = "".join(a for a in first.axes if a not in pins)
        self.dtype = store[0].dtype
        self._fill = store[0].fill
        self._size: list[int] = list(first.shape)
        self._shifts: list[list[int]] = [[0] * len(first.shape) for _ in levels]
        if grid is not None:
            for level, shift in zip(levels, self._shifts):
                for a, s in _placement(level, grid).items():
                    i = first.axes.index(a)
                    self._size[i], shift[i] = grid.shape[grid.axes.index(a)], s
            _check_extents(levels, self._shifts, self._size, grid)
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(first.axes, self._size) if a in self.axes)
        self.voxel_size_nm: dict[str, float] | None = first.voxel_nm()
        self.access = "plane" if self._plane_is_cheap(levels) else "chunk"
        cache: dict[tuple[int, tuple[int, ...]], np.ndarray] = {}       # decoded units of every part, oldest first
        self._parts = [_Part(io, level, i, cache) for i, level in enumerate(levels)]

    def _plane_is_cheap(self, levels: list[_Level]) -> bool:
        """Whether one whole presented y-x plane is a read to ask for: the units (chunks, or the inner chunks of
        shards) under it number at most PLANE_UNITS and decode to at most CACHE_BYTES, and the plane itself is at
        most PLANE_BYTES. The plane that costs most is one at the first z of some part: the parts it crosses."""
        axes = self._stored_axes
        y, x = axes.index("y"), axes.index("x")
        costs = []                                  # per part: (units under one of its planes, their decoded bytes)
        for level in levels:
            unit = level.storage.unit if level.storage is not None else level.shape
            units = -(-level.shape[y] // unit[y]) * -(-level.shape[x] // unit[x])
            costs.append((units, units * int(np.prod(unit)) * self.dtype.itemsize))
        if "z" in axes:
            z = axes.index("z")
            spans = [(shift[z], shift[z] + level.shape[z]) for level, shift in zip(levels, self._shifts)]
            groups = [[j for j, (lo, hi) in enumerate(spans) if lo <= max(start, 0) < hi] for start, _ in spans]
        else:
            groups = [list(range(len(levels)))]
        units = max(sum(costs[j][0] for j in group) for group in groups)
        decoded = max(sum(costs[j][1] for j in group) for group in groups)
        plane = self._size[y] * self._size[x] * self.dtype.itemsize
        return units <= PLANE_UNITS and decoded <= CACHE_BYTES and plane <= PLANE_BYTES

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        """numpy-style selection of the presented array: one int or slice per axis (an axis left out is whole), an
        int drops its axis."""
        sels: list[int | slice] = [self._pins[a] if a in self._pins else region.get(a, slice(None))
                                   for a in self._stored_axes]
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
        """Voxels [lo, hi) of the presented grid. Whatever lies outside every part, and every unit of a part that
        was never written, is fill_value; only the units under the box inside a part are fetched."""
        out = np.full([h - l for l, h in zip(lo, hi)], self._fill, self.dtype)
        for part, shift in zip(self._parts, self._shifts):
            # the same box in the part's own index, clipped to its extent
            p_lo = [max(l - s, 0) for l, s in zip(lo, shift)]
            p_hi = [min(h - s, n) for h, s, n in zip(hi, shift, part.level.shape)]
            if any(h <= l for l, h in zip(p_lo, p_hi)):
                continue
            where = tuple(slice(l + s - o, h + s - o) for l, h, s, o in zip(p_lo, p_hi, shift, lo))
            part.read_into(out[where], p_lo, p_hi)
        return out


def _range(fh: BinaryIO, offset: int, count: int, where: str) -> bytes:
    fh.seek(offset)
    data = fh.read(count)
    if len(data) != count:
        raise ValueError(f"{where}: the shard ends after {len(data)} of these {count} bytes")
    return data


def _shard_index(fh: BinaryIO, storage: _Storage, url: str) -> np.ndarray:
    """The index of the shard open as `fh`: (offset, length) in bytes of each inner chunk, in C order."""
    size, count = fh.seek(0, 2), storage.index_bytes
    if size < count:
        raise ValueError(f"{url}: {size} bytes are too few for a shard index of {count}")
    data = _range(fh, size - count if storage.index_at_end else 0, count, f"{url} shard index")
    if storage.index_crc:
        data = _checked(data, f"{url} shard index")
    index = np.frombuffer(data, storage.index_dtype).reshape(*storage.per_shard, 2)
    held = index[(index != MISSING).any(axis=-1)].astype(object)    # Python ints: no overflow in offset + length
    if any(offset + length > size for offset, length in held):
        raise ValueError(f"{url}: its shard index points past its {size} bytes")
    return index


def _read(io: IO, url: str, work: Callable[[BinaryIO], T]) -> T | None:
    """What `work` makes of the object open for reading, or None when the server says 404 (in a Zarr store: this
    key was never written)."""
    try:
        try:
            with io.open(url) as fh:
                return work(fh)
        except NeedsFetch:      # no Content-Length, or a server without Range: stage the object whole
            with io.fetch(url).open("rb") as fh:
                return work(fh)
    except Exception as e:      # io raises its HTTP client's status error; 404 is the only status read as absence
        if getattr(getattr(e, "response", None), "status_code", None) == 404:
            return None
        raise


def _json(io: IO, url: str) -> dict | None:
    data = _read(io, url, lambda fh: fh.read())
    if data is None:
        return None
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _ints(listed: object) -> tuple[int, ...]:
    """A shape from metadata; () when it is not a list of whole numbers."""
    if not isinstance(listed, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in listed):
        return ()
    return tuple(listed)


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _fill(value: object, dtype: np.dtype, url: str) -> np.generic:
    """Zarr v3 `fill_value` as a scalar of `dtype`: a JSON number or boolean, and for a float also "NaN",
    "Infinity", "-Infinity" or its bits as a hex string ("0x7fc00000")."""
    if dtype.kind == "f" and isinstance(value, str):
        if value in ("NaN", "Infinity", "-Infinity"):
            return dtype.type(value.replace("Infinity", "inf"))
        if value.startswith("0x") and len(value) == 2 + 2 * dtype.itemsize:
            return np.frombuffer(bytes.fromhex(value[2:]), dtype.newbyteorder(">"))[0].astype(dtype)
    is_bool = isinstance(value, bool)
    if (dtype.kind == "b" and is_bool) or (dtype.kind == "f" and isinstance(value, (int, float)) and not is_bool):
        return dtype.type(value)
    if dtype.kind in "iu" and isinstance(value, float) and value.is_integer():
        value = int(value)                                  # 0.0 written for an integer type
    if dtype.kind in "iu" and isinstance(value, int) and not is_bool \
            and np.iinfo(dtype).min <= value <= np.iinfo(dtype).max:
        return dtype.type(value)
    raise ValueError(f"{url}: fill_value {value!r} is not a value of {dtype}")


def _axes(listed: object, where: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes`: objects with a name
    (OME-Zarr 0.4 and 0.5) or bare names (0.3, which states no unit)."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name")).lower() if isinstance(a, dict) else a.lower() if isinstance(a, str) else ""
             for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (not names or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != len(names)
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{where} multiscales axes {listed!r} are not distinct axes named t, c, z, y, x with y "
                         "and x among them")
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


def _strip(url: str) -> str:
    """The url of a group or array without a trailing slash, from that url or the one of its `zarr.json`."""
    url = url.rstrip("/")
    return url[:-len("/zarr.json")] if url.endswith("/zarr.json") else url


def _node(io: IO, url: str, what: str) -> dict:
    """`zarr.json` of the Zarr v3 node at `url`."""
    meta = _json(io, f"{url}/zarr.json")
    if meta is None:
        raise FileNotFoundError(f"{url}/zarr.json not found (HTTP 404): {what} must be the group of an OME-Zarr "
                                "0.5 image (<image> or <image>/zarr.json); a Zarr v2 store (.zattrs, .zarray) has "
                                "no zarr.json, and this snippet reads one only as params.grid, never as a url")
    if meta.get("zarr_format") != 3:
        raise ValueError(f"{url}/zarr.json: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v3")
    return meta


def _image(group: str, kind: str, doc: str, ome: dict, listed: object) -> _Image:
    """The image the first multiscale of `listed` describes; `doc` is the document that holds it."""
    ms = _dicts(listed)[0]
    datasets = [d for d in _dicts(ms.get("datasets")) if isinstance(d.get("path"), str)]
    if not datasets:
        raise ValueError(f"{doc}: its first multiscale lists no datasets")
    if kind == V2 and "axes" not in ms:
        raise ValueError(f"{doc}: its multiscales name no axes (OME-Zarr before 0.3), and an array is placed on a "
                         "grid by the scale and translation of named axes")
    axes, units = _axes(ms.get("axes"), doc)
    upper = ms.get("coordinateTransformations")
    levels = [(d["path"], _transform(len(axes), [d.get("coordinateTransformations"), upper])) for d in datasets]
    return _Image(group, kind, axes, units, levels, ome)


def _image_v3(io: IO, group: str, meta: dict, what: str) -> tuple[_Image, int | None]:
    """The OME-Zarr 0.5 image whose group is the Zarr v3 node `group` with `zarr.json` `meta`; or, when that node
    is an array (allowed for params.grid only), the image in the directory above and the index of that array
    among its levels."""
    path: str | None = None
    if meta.get("node_type") == "array":
        above, _, path = group.rpartition("/")
        if what != "params.grid":
            raise ValueError(f"{group} is a Zarr v3 array, not an image group: bind the group that names it as a "
                             f"level, {above} when it is the directory above; with params.grid the level that has "
                             "the grid's voxel size is read, otherwise the first, or the one params.level names")
        group, meta = above, _node(io, above, what)
    attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
    ome = attrs.get("ome")
    if (meta.get("node_type") != "group" or not isinstance(ome, dict)
            or not _dicts(ome.get("multiscales"))):
        found = sorted(str(k)[:40] for k in (ome if isinstance(ome, dict) else attrs))[:20]
        names = (attrs.get("cellmap") or {}).get("annotation") if isinstance(attrs.get("cellmap"), dict) else None
        classes = names.get("class_names") if isinstance(names, dict) else None
        offer = (f". It is a CellMap annotation crop; its classes, each expected as an image group {group}/<class> "
                 f"next to {group}/all, are {[str(n)[:40] for n in classes[:100]]}"
                 if isinstance(classes, list) and classes else "")
        raise ValueError(f"{group}/zarr.json (node_type {meta.get('node_type')!r}) has no "
                         f"attributes.ome.multiscales (found "
                         f"{'attributes.ome' if isinstance(ome, dict) else 'attributes'} keys {found}): {what} "
                         "must be one OME-Zarr 0.5 image, not a plate, a well, a labels group or a group of "
                         f"images{offer}")
    image = _image(group, V3, f"{group}/zarr.json", ome, ome["multiscales"])
    return image, None if path is None else _level_named(image, path, what)


def _image_v2(group: str, attrs: dict) -> _Image:
    """The OME-Zarr image whose Zarr v2 group `group` has the `.zattrs` `attrs` (a grid only)."""
    if not _dicts(attrs.get("multiscales")):
        raise ValueError(f"{group}/.zattrs has no multiscales (found keys {sorted(str(k)[:40] for k in attrs)[:20]}"
                         "): params.grid must be an OME-Zarr image or one of its level arrays, not a plate, a "
                         "well, a labels group or a group of images")
    return _image(group, V2, f"{group}/.zattrs", attrs, attrs["multiscales"])


def _level_named(image: _Image, path: str, what: str) -> int:
    """The index of the level of `image` whose array is `<group>/<path>`."""
    found = [i for i, (listed, _) in enumerate(image.levels) if listed.strip("/") == path]
    if not found:
        raise ValueError(f"{what} {image.group}/{path} is an array that the multiscales of {image.group} do not "
                         f"name. The {image.describe_levels()}")
    return found[0]


def _number(image: _Image, level: object) -> int:
    """params.level as an index into the levels of `image`."""
    if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level < len(image.levels):
        raise ValueError(f"params.level must be an index from 0 to {len(image.levels) - 1} into the levels of "
                         f"{image.group}, got {level!r}. The {image.describe_levels()}")
    return level


def _level(io: IO, image: _Image, number: int, read: bool) -> _Level:
    """Level `number` of `image`, from the array's own metadata document. `read`: whether its voxels will be read,
    so that its storage has to be one this snippet reads; of a grid only the shape is taken."""
    v3 = image.kind == V3
    level_url = f"{image.group}/{image.levels[number][0].strip('/')}"
    doc = f"{level_url}/" + ("zarr.json" if v3 else ".zarray")
    array = _json(io, doc)
    if array is None:
        raise FileNotFoundError(f"{doc} not found (HTTP 404): the multiscales of {image.group} name this level, "
                                f"but it is no Zarr {'v3' if v3 else 'v2'} array")
    if array.get("zarr_format") != (3 if v3 else 2) or (v3 and array.get("node_type") != "array"):
        raise ValueError(f"{doc}: zarr_format {array.get('zarr_format')!r}, node_type {array.get('node_type')!r}; "
                         f"a level of {image.group} ({image.kind}) must be a Zarr {'v3' if v3 else 'v2'} array")
    shape = _ints(array.get("shape"))
    if not shape or min(shape) < 0:
        raise ValueError(f"{doc}: shape {array.get('shape')!r}")
    if len(shape) != len(image.axes):
        raise ValueError(f"{doc}: shape {list(shape)} has {len(shape)} axes, the multiscales of {image.group} name "
                         f"{len(image.axes)} ({image.axes})")
    names = array.get("dimension_names")
    if isinstance(names, list) and all(isinstance(n, str) for n in names):
        lower = [n.lower() for n in names]
        if lower != list(image.axes) and sorted(lower) == sorted(image.axes):
            raise ValueError(f"{doc} dimension_names {lower} contradict the order of the multiscales axes "
                             f"{list(image.axes)} of {image.group}")
    if read and not v3:
        raise ValueError(f"{level_url} is a Zarr v2 array: this snippet reads the voxels of Zarr v3 arrays only")
    return _Level(level_url, image, number, shape, _Storage(array, level_url, shape) if read else None)


def _open_grid(io: IO, url: str) -> _Level:
    """The level params.grid names. `url` is an image group or one of its level arrays, on Zarr v3 or v2, or the
    metadata document of either (zarr.json; .zattrs or .zgroup of a v2 group, .zarray of a v2 array). A url that
    is no document is tried as a Zarr v3 node, then as a Zarr v2 array, then as a Zarr v2 group. A group stands
    for its first level."""
    bare = url.rstrip("/")
    node, docs = bare, ["zarr.json", ".zarray", ".zattrs"]
    for name in ("zarr.json", ".zarray", ".zattrs", ".zgroup"):
        if bare.endswith(f"/{name}"):
            node, docs = bare[:-len(name) - 1], [".zattrs" if name == ".zgroup" else name]
    doc, meta = docs[0], None
    for doc in docs:
        meta = _json(io, f"{node}/{doc}")
        if meta is not None:
            break
    if meta is None:
        raise FileNotFoundError(f"params.grid {url}: {', '.join(f'{node}/{d}' for d in docs)} not found (HTTP "
                                "404). params.grid must be an OME-Zarr image, whose first level is then the grid, "
                                "or one of its level arrays: on Zarr v3 (OME-Zarr 0.5) <image>, <image>/zarr.json, "
                                "<image>/s0 or <image>/s0/zarr.json; on Zarr v2 (OME-Zarr 0.4) <image>, "
                                "<image>/.zattrs, <image>/s0 or <image>/s0/.zarray")
    number: int | None
    if doc == "zarr.json":
        if meta.get("zarr_format") != 3:
            raise ValueError(f"{node}/zarr.json: zarr_format {meta.get('zarr_format')!r} is not 3")
        image, number = _image_v3(io, node, meta, "params.grid")
    elif doc == ".zarray":
        group, _, path = node.rpartition("/")
        attrs = _json(io, f"{group}/.zattrs")
        if attrs is None:
            raise FileNotFoundError(f"params.grid {node} is a Zarr v2 array, but {group}/.zattrs not found (HTTP "
                                    "404): the grid must be a level of an OME-Zarr image, whose group, the "
                                    "directory above the array, holds the multiscales that place it")
        image = _image_v2(group, attrs)
        number = _level_named(image, path, "params.grid")
    else:
        image, number = _image_v2(node, meta), None
    return _level(io, image, 0 if number is None else number, read=False)


def _fitting(image: _Image, grid: _Level) -> int | None:
    """The index of the first level of `image` that has the grid level's voxel size on every spatial axis; None
    when it has none."""
    spatial = [a for a in image.axes if a in "zyx"]
    for number in range(len(image.levels)):
        pairs = [(image.geometry(number, a), grid.geometry(a)) for a in spatial]
        if all(own is not None and other is not None and own[2] == other[2] and own[0] > 0
               and abs(own[0] - other[0]) <= 1e-6 * other[0] for own, other in pairs):
            return number
    return None


def _fitting_levels(images: list[_Image], grid: _Level) -> list[int]:
    """For each image the level that has the voxel size of `grid`. The error for those that have none lists the
    levels of each of them and of the grid's image, so that they can be left out or bound on another grid level."""
    spatial = sorted(a for a in grid.axes if a in "zyx")
    for image in images:
        if sorted(a for a in image.axes if a in "zyx") != spatial:
            raise ValueError(f"{image.group} has axes {image.axes}, params.grid {grid.url} has {grid.axes}: an "
                             "array is placed on a grid with the same spatial axes")
    sizes = {a: grid.geometry(a) for a in grid.axes if a in "zyx"}
    if any(g is None or g[0] <= 0 for g in sizes.values()):
        raise ValueError(f"params.grid {grid.url} has no multiscales scale for its level (found {grid.transform}), "
                         f"so nothing can be placed on it. The {grid.describe_levels()}")
    numbers = [_fitting(image, grid) for image in images]
    lacking = [image for image, number in zip(images, numbers) if number is None]
    if lacking:
        size = ", ".join(f"{a} {g[0]:g} {g[2] or '(no unit)'}" for a, g in sizes.items() if g is not None)
        more = f"; and {len(lacking) - 20} more" if len(lacking) > 20 else ""
        raise ValueError(f"{len(lacking)} of the {len(images)} urls have no level with the voxel size of "
                         f"params.grid {grid.url} ({size}), and a level is never resampled onto a grid: "
                         + "; ".join(image.describe_levels() for image in lacking[:20]) + more
                         + f". The {grid.describe_levels()}. Leave these urls out, or bind them in an entry of "
                         "their own whose params.grid is a level of their voxel size (the level array, "
                         "<grid image>/<path>) and whose raw is read at that level")
    return [number for number in numbers if number is not None]


def _placement(level: _Level, grid: _Level) -> dict[str, int]:
    """Per spatial axis, the index on `grid` of `level`'s voxel 0: (translation - grid translation) / scale. The
    two levels must have the same spatial axes and scale, and the shift must be whole voxels; an error names the
    levels of both images, so that a pair of levels that fits can be chosen."""
    choices = f"{level.describe_levels()}. {grid.describe_levels()}"
    spatial = [a for a in level.axes if a in "zyx"]
    if sorted(spatial) != sorted(a for a in grid.axes if a in "zyx"):
        raise ValueError(f"{level.url} has axes {level.axes}, params.grid {grid.url} has {grid.axes}: an array is "
                         "placed on a grid with the same spatial axes")
    shift: dict[str, float] = {}
    for a in spatial:
        own, other = level.geometry(a), grid.geometry(a)
        if own is None or other is None or own[0] <= 0 or other[0] <= 0:
            raise ValueError(f"params.grid needs a multiscales scale for both levels; {level.url} has "
                             f"{level.transform}, {grid.url} has {grid.transform}. {choices}")
        if own[2] != other[2]:
            raise ValueError(f"axis {a}: {level.url} is in {own[2]!r}, params.grid {grid.url} in {other[2]!r}; "
                             "the two cannot be compared (a unit must be an NGFF length unit, or the same on both)")
        if abs(own[0] - other[0]) > 1e-6 * other[0]:
            raise ValueError(f"axis {a}: {level.url} has scale {own[0]:g} {own[2] or ''}, params.grid {grid.url} "
                             f"has {other[0]:g}; an array is only placed on a grid of its own voxel size, so "
                             "choose the level of each image that has the same scale (for the urls params.level, "
                             "or none: the level with the grid's scale is then read of each url; for the grid, "
                             f"the url of its level array, <grid image>/<path>). {choices}")
        shift[a] = (own[1] - other[1]) / other[0]
    if any(abs(s - round(s)) > WHOLE for s in shift.values()):
        raise ValueError(f"{level.url} voxel 0 lies at {({a: round(s, 4) for a, s in shift.items()})} voxels of "
                         f"params.grid {grid.url}, which is not a whole number of voxels on every axis: the two "
                         f"levels are not on one grid. {choices}")
    return {a: int(round(s)) for a, s in shift.items()}


def _check_extents(levels: list[_Level], shifts: list[list[int]], size: list[int], grid: _Level) -> None:
    """Every placed level must lie on the grid at least in part, and no two may share a voxel: which of them a
    voxel would be read from is not this reader's to choose."""
    spatial = [i for i, a in enumerate(levels[0].axes) if a in "zyx"]
    names = "".join(levels[0].axes[i] for i in spatial)
    spans = [[(shift[i], shift[i] + level.shape[i]) for i in spatial] for level, shift in zip(levels, shifts)]

    def said(k: int) -> str:
        return f"{levels[k].url} ({names} " + " x ".join(f"{lo}..{hi - 1}" for lo, hi in spans[k]) + ")"

    outside = [k for k, span in enumerate(spans)
               if any(hi <= 0 or lo >= size[i] for (lo, hi), i in zip(span, spatial))]
    if outside:
        raise ValueError(f"{len(outside)} of the {len(levels)} urls lie wholly outside params.grid {grid.url} "
                         f"({grid.axes} {list(grid.shape)}) and are no part of that image: "
                         + "; ".join(said(k) for k in outside[:20])
                         + (f"; and {len(outside) - 20} more" if len(outside) > 20 else "")
                         + f". The {levels[outside[0]].describe_levels()}. The {grid.describe_levels()}")
    group = list(range(len(spans)))                 # per url, the first url of the group it overlaps into
    for k, span in enumerate(spans):
        for j in range(k):
            if all(lo < other_hi and other_lo < hi for (lo, hi), (other_lo, other_hi) in zip(span, spans[j])):
                joined, kept = max(group[j], group[k]), min(group[j], group[k])
                group = [kept if g == joined else g for g in group]
    groups = [[k for k, g in enumerate(group) if g == first] for first in sorted(set(group))]
    groups = [members for members in groups if len(members) > 1]
    if groups:
        raise ValueError(f"{sum(len(members) for members in groups)} of the {len(levels)} urls overlap on "
                         f"params.grid {grid.url}, in {len(groups)} group{'s' if len(groups) > 1 else ''}: "
                         + "; ".join(f"group {n}: " + ", ".join(said(k) for k in members[:20])
                                     + (f", and {len(members) - 20} more" if len(members) > 20 else "")
                                     for n, members in enumerate(groups[:20], 1))
                         + (f"; and {len(groups) - 20} more groups" if len(groups) > 20 else "")
                         + ". Several urls are one array only where no two of them hold the same voxel, and which "
                         "of them a voxel is read from is not this reader's to choose: keep urls of each group "
                         "that do not overlap each other (one, when they all do), or bind the others in entries "
                         "of their own")


def _channels(ome: dict, count: int) -> list[str]:
    """What the image calls each of its `count` channels (`omero.channels[].label`), '' where it does not say."""
    omero = ome.get("omero") if isinstance(ome.get("omero"), dict) else {}
    labels = [str(ch.get("label") or "")[:80] for ch in _dicts(omero.get("channels"))]
    return labels if len(labels) == count else [""] * count


def _index(params: dict, key: str, level: _Level) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    if key not in level.axes:
        raise ValueError(f"params.{key} is set but {level.url} has no {key} axis (axes {level.axes} "
                         f"{list(level.shape)})")
    n = level.shape[level.axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        offers = ""
        if key == "c":
            labels = _channels(level.ome, n)
            offers = (". The channels are " + ", ".join(f"{i}: {label!r}" for i, label in enumerate(labels[:100]))
                      if any(labels) else f". {level.group}/zarr.json names no channels (omero.channels)")
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {level.url} "
                         f"({level.axes} {list(level.shape)}), got {value!r}{offers}")
    return value


def _same(levels: list[_Level]) -> None:
    """Several urls are one array: each must have the first one's axes, data type, fill value and, on the axes
    that are not placed (t, c), its length."""
    first = levels[0]
    for level in levels[1:]:
        a, b = first.storage, level.storage
        if a is None or b is None:
            continue
        differs = [f"axes {first.axes} and {level.axes}"] if level.axes != first.axes else []
        if a.dtype != b.dtype:
            differs.append(f"data_type {a.dtype} and {b.dtype}")
        if not (a.fill == b.fill or (a.fill != a.fill and b.fill != b.fill)):
            differs.append(f"fill_value {a.fill!r} and {b.fill!r}")
        if not differs:
            differs = [f"{n} and {m} along {axis}" for axis, n, m in zip(first.axes, first.shape, level.shape)
                       if axis not in "zyx" and n != m]
        if differs:
            raise ValueError(f"{first.url} and {level.url} cannot be one array: they have "
                             f"{', '.join(differs)}. Bind them in separate entries")


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} reads at least one image group, got no urls")
    grid_url = src.params.get("grid")
    if grid_url is not None and not isinstance(grid_url, str):
        raise ValueError("params.grid must be the url of an OME-Zarr image group (its first level is the grid) or "
                         f"of one of its level arrays (<image>/s0), on Zarr v3 or v2, got {grid_url!r}")
    if grid_url is None and len(src.urls) > 1:
        raise ValueError(f"{NAME} got {len(src.urls)} urls and no params.grid: several images are one array only "
                         "on the grid of another image, where each is placed by its translation. Set params.grid "
                         "to the image they are crops of (normally the raw), or bind one url per entry")
    images = [_image_v3(io, _strip(url), _node(io, _strip(url), "the url"), "the url")[0] for url in src.urls]
    grid = _open_grid(io, grid_url) if grid_url is not None else None
    level = src.params.get("level")
    if level is not None:                           # one index for every url
        numbers = [_number(image, level) for image in images]
    elif grid is not None:                          # per url, the level on the grid's voxel size
        numbers = _fitting_levels(images, grid)
    else:
        numbers = [0] * len(images)
    levels = [_level(io, image, number, read=True) for image, number in zip(images, numbers)]
    _same(levels)
    first = levels[0]
    pins = {a: i for a in "tc" for i in [_index(src.params, a, first)] if i is not None}
    if "t" in first.axes and "t" not in pins:
        if first.shape[first.axes.index("t")] != 1:
            raise ValueError(f"{first.url} has {first.shape[first.axes.index('t')]} timepoints ({first.axes} "
                             f"{list(first.shape)}); set params.t to the one to read, from 0 (with a reason in "
                             "the binding)")
        pins["t"] = 0
    return _GridArray(io, levels, pins, grid)
