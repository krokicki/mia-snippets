"""One resolution level of an OME-Zarr image at a plain HTTP(S) URL, or the same level of several such images as
one array, presented on the voxel grid of another OME-Zarr level. Each image is NGFF 0.5 on Zarr v3 (`zarr.json`)
or NGFF 0.4 and earlier on Zarr v2 (`.zattrs`, `.zarray`), and the grid's image may be of the other version.

Each URL is an image group (`<image>`), its metadata object (`<image>/zarr.json` or `<image>/.zattrs`), or one of
its level arrays (`<image>/s0`, `<image>/s0/zarr.json`, `<image>/s0/.zarray`). The group's `multiscales`
(`attributes.ome.multiscales` of a `zarr.json`, the top level of a `.zattrs`) names the level arrays, their axes
and where each level's voxels lie (`scale` and `translation`). `params.level` picks one; without it a group url
means its first level (full resolution), or, with `params.grid`, its level of the grid's voxel size. With
`params.grid`, the url of another image (normally the raw a label pairs with) or of one of its level arrays, the
array has that level's spatial shape: voxel 0 of each image sits at index (translation - grid translation) /
scale, and every voxel outside the images reads as `fill_value`. Labels that are offset crops of one raw then pair
with it shape for shape, and several crops that do not overlap are one label array. The level's own metadata says
how it is stored. Zarr v3: a regular chunk grid whose chunks are one object each, or shards (`sharding_indexed`),
of which only the index and the inner chunks under the region asked for are read, by range. Zarr v2: one object
per chunk, no filters, an optional compressor. Chunk keys are derived from the metadata, so a store with no
directory index (an S3 bucket over https) works; a chunk object the server answers 404 for, and an inner chunk its
shard's index marks as missing, were never written and read as `fill_value`.

The images may be CellMap annotations: a crop group (`<crop>`, `cellmap.annotation.class_names` in its
attributes) holds one image per class (`<crop>/<class>`) next to `<crop>/all`, and each class image says what its
values mean (`cellmap.annotation`: `class_name`, `annotation_type` with its `encoding`) and, on each level array,
how many voxels have each encoded value (`complement_counts`). `params.class_name` is checked against that, and
the errors of a class that does not fit and of a url that is a crop group say what the files offer.
"""
import json
import zlib
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr-http-grid-cellmap-krokicki-447"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
CACHE_BYTES = 256 << 20                          # decoded (inner) chunks kept per array (most recently used)
PLANE_UNITS = 256                                # access is "plane" when one presented y-x plane lies in at most this
PLANE_BYTES = 256 << 20                          # many (inner) chunks, and is itself at most this many bytes
WHOLE = 1e-4                                     # a shift this close to a whole number of voxels is whole
CLASSES = 100                                    # the classes of a crop group an error looks at and names
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself
SUFFIXES = {"zarr.json": ("zarr.json",), ".zattrs": (".zattrs",), ".zgroup": (".zattrs",), ".zarray": (".zarray",)}
PROBES = ("zarr.json", ".zarray", ".zattrs")     # the metadata objects tried for a url that names none, in order
IMAGE = ("an OME-Zarr image group (<image>, <image>/zarr.json for Zarr v3, <image>/.zattrs for Zarr v2) or one of "
         "its level arrays (<image>/s0, <image>/s0/zarr.json, <image>/s0/.zarray)")
MISSING = 2 ** 64 - 1                            # offset and length of an inner chunk a shard does not hold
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


class _Chain2:
    """How a Zarr v2 `.zarray` makes one chunk's bytes: no filters, an optional compressor (`zstd`, `blosc`, `gzip`,
    `zlib`), the chunk in C or F order and in the byte order its `dtype` names."""

    def __init__(self, meta: dict, stored: np.dtype, where: str):
        if meta.get("filters"):
            raise ValueError(f"{where}: filters {meta['filters']!r} are not read by this snippet")
        self._order = meta.get("order", "C")
        if self._order not in ("C", "F"):
            raise ValueError(f"{where}: order {self._order!r} is not C or F")
        compressor = meta.get("compressor")
        kind = compressor.get("id") if isinstance(compressor, dict) else None
        self._unpack: Callable[[bytes], bytes] | None = None
        if kind == "zstd":
            self._unpack = lambda b: bytes(imagecodecs.zstd_decode(b))
        elif kind == "blosc":
            self._unpack = lambda b: bytes(imagecodecs.blosc_decode(b))
        elif kind in ("gzip", "zlib"):
            self._unpack = lambda b: zlib.decompress(b, 47)     # either header
        elif compressor is not None:
            raise ValueError(f"{where}: compressor {compressor!r} is not read here: this snippet reads a Zarr v2 "
                             "array with no compressor or with zstd, blosc, gzip or zlib")
        self._stored = stored

    def decode(self, data: bytes, shape: tuple[int, ...], where: str) -> np.ndarray:
        """The chunk of `shape` (always whole, as Zarr v2 stores it) in the native byte order."""
        if self._unpack is not None:
            data = self._unpack(data)
        if len(data) != int(np.prod(shape)) * self._stored.itemsize:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {self._stored} chunk of {shape} holds "
                             f"{int(np.prod(shape)) * self._stored.itemsize}")
        chunk = np.frombuffer(data, self._stored).reshape(shape, order=self._order)
        return chunk.astype(self._stored.newbyteorder("="), copy=False)


class _Storage:
    """How a level array's metadata (`zarr.json`, or `.zarray` for Zarr v2) says it is stored: dtype, fill value,
    chunk grid, chunk keys and codecs."""

    def __init__(self, meta: dict, url: str, shape: tuple[int, ...], version: int):
        self.url = url
        self.sharded = False
        if version == 2:
            self._v2(meta, shape)
        else:
            self._v3(meta, shape)

    def _v2(self, meta: dict, shape: tuple[int, ...]) -> None:
        url = f"{self.url}/.zarray"
        try:
            stored = np.dtype(meta.get("dtype"))
        except TypeError:
            stored = np.dtype("V1")
        if stored.kind not in "biuf" or not isinstance(meta.get("dtype"), str):
            raise ValueError(f"{url}: dtype {meta.get('dtype')!r} is not a boolean, integer or float type")
        self.dtype = stored.newbyteorder("=")
        self.chunks = self.unit = _ints(meta.get("chunks"))
        if len(self.chunks) != len(shape) or min(self.chunks) < 1:
            raise ValueError(f"{url}: shape {shape} with chunks {self.chunks}")
        separator = meta.get("dimension_separator") or "."
        if separator not in ("/", "."):
            raise ValueError(f"{url}: dimension_separator {separator!r}")
        self._prefix, self._separator = [], separator
        fill = meta.get("fill_value")
        self.fill = _fill(0 if fill is None else fill, self.dtype, url)     # null: no fill value was chosen
        self.chain: _Chain | _Chain2 = _Chain2(meta, stored, url)

    def _v3(self, meta: dict, shape: tuple[int, ...]) -> None:
        url = self.url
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


class _Level:
    """One level array of an image: its url and shape, and what the image group's multiscales say about it: the
    axes, each axis's unit, and the level's scale and translation (voxel i of an axis lies at scale * i +
    translation). `storage` is None for a level that is only a grid: its voxels are never read here.
    `version` is the Zarr version of the image (2 or 3) and `doc` the object that holds its multiscales.
    `annotation` is the image group's `cellmap.annotation` and `counts` the level array's own (of a Zarr v3 array;
    a v2 array keeps it in a `.zattrs` that is read only for an error), each None when the node has none."""

    def __init__(self, url: str, group: str, version: int, shape: tuple[int, ...], axes: str,
                 units: list[str | None], transform: Transform | None, levels: list[tuple[str, Transform | None]],
                 ome: dict, storage: _Storage | None, annotation: dict | None = None, counts: dict | None = None):
        self.url, self.group, self.shape, self.axes, self.units = url, group, shape, axes, units
        self.version, self.doc = version, f"{group}/{'zarr.json' if version == 3 else '.zattrs'}"
        self.transform, self.levels, self.ome, self.storage = transform, levels, ome, storage
        self.annotation, self.counts = annotation, counts

    def class_name(self) -> str | None:
        """The CellMap class the image says it annotates; None when it does not say."""
        name = self.annotation.get("class_name") if self.annotation is not None else None
        return name if isinstance(name, str) else None

    def geometry(self, axis: str) -> tuple[float, float, str | None] | None:
        """(scale, translation, unit) of a stored axis, in nm when its unit is one this snippet knows (the unit
        is then 'nanometer'), else in the file's own unit; None when the level has no usable scale."""
        return _geometry(self.axes, self.units, self.transform, axis)

    def voxel_nm(self) -> dict[str, float] | None:
        """The level's scale in nm per spatial axis; None when a spatial axis has no scale or no known length unit."""
        found = {a: self.geometry(a) for a in self.axes if a in "zyx"}
        if any(g is None or g[2] != "nanometer" or g[0] <= 0 for g in found.values()):
            return None
        return {a: g[0] for a, g in found.items() if g is not None}

    def describe_levels(self) -> str:
        """The levels of this array's image, each with its scale and translation in storage order of the axes."""
        said = [f"{i}: path {path!r}, scale {list(t[0])}, translation {list(t[1])}" if t
                else f"{i}: path {path!r}, no scale" for i, (path, t) in enumerate(self.levels[:100])]
        return (f"levels of {self.group} (axes {self.axes}, units {sorted({str(u) for u in self.units})}): "
                + "; ".join(said))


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


def _geometry(axes: str, units: list[str | None], transform: Transform | None,
              axis: str) -> tuple[float, float, str | None] | None:
    """(scale, translation, unit) of the stored axis `axis` of a level with that transform; see _Level.geometry."""
    if transform is None:
        return None
    i = axes.index(axis)
    factor = NM_PER_UNIT.get(str(units[i]))
    if factor is None:
        return transform[0][i], transform[1][i], units[i]
    return transform[0][i] * factor, transform[1][i] * factor, "nanometer"


def _like(axes: str, units: list[str | None], levels: list[tuple[str, Transform | None]], grid: _Level) -> int:
    """The index of the first of an image's `levels` that has the grid level's scale on every spatial axis; 0 when
    none has (the placement then says so, with the levels of both images)."""
    for i, (_, transform) in enumerate(levels):
        pairs = [(_geometry(axes, units, transform, a), grid.geometry(a) if a in grid.axes else None)
                 for a in axes if a in "zyx"]
        if all(own is not None and other is not None and own[2] == other[2] and other[0] > 0
               and abs(own[0] - other[0]) <= 1e-6 * other[0] for own, other in pairs):
            return i
    return 0


class _Node:
    """One Zarr node as its metadata says: its Zarr `version` (2 or 3), whether it is an array, the array's
    metadata document (`zarr.json` or `.zarray`; {} for a group) and the node's attributes (those of a `zarr.json`,
    or the `.zattrs` of a Zarr v2 group; the `.zattrs` of a v2 array is not read here)."""

    def __init__(self, url: str, version: int, is_array: bool, meta: dict, attrs: dict):
        self.url, self.version, self.is_array, self.meta, self.attrs = url, version, is_array, meta, attrs
        self.doc = f"{url}/zarr.json" if version == 3 else f"{url}/{'.zarray' if is_array else '.zattrs'}"

    def group_doc(self) -> tuple[str, ...]:
        """The metadata object a group of this node's Zarr version is found by."""
        return ("zarr.json",) if self.version == 3 else (".zattrs",)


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
    """A `fill_value` (Zarr v3, or v2's) as a scalar of `dtype`: a JSON number or boolean, and for a float also "NaN",
    "Infinity", "-Infinity" or its bits as a hex string ("0x7fc00000")."""
    if dtype.kind == "f" and isinstance(value, str):
        if value in ("NaN", "Infinity", "-Infinity"):
            return dtype.type(value.replace("Infinity", "inf"))
        if value.startswith("0x") and len(value) == 2 + 2 * dtype.itemsize:
            return np.frombuffer(bytes.fromhex(value[2:]), dtype.newbyteorder(">"))[0].astype(dtype)
    is_bool = isinstance(value, bool)
    if dtype.kind == "b" and value in (0, 1):               # Zarr v2 writes false, or 0 for no fill value
        return dtype.type(value)
    if dtype.kind == "f" and isinstance(value, (int, float)) and not is_bool:
        return dtype.type(value)
    if dtype.kind in "iu" and isinstance(value, float) and value.is_integer():
        value = int(value)                                  # 0.0 written for an integer type
    if dtype.kind in "iu" and isinstance(value, int) and not is_bool \
            and np.iinfo(dtype).min <= value <= np.iinfo(dtype).max:
        return dtype.type(value)
    raise ValueError(f"{url}: fill_value {value!r} is not a value of {dtype}")


def _axes(listed: object, doc: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (objects with a name and a
    unit; NGFF 0.3 lists the bare names)."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (not names or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != len(names)
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{doc} multiscales axes {listed!r} are not distinct axes named t, c, z, y, x with y and "
                         "x among them")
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


def _strip(url: str) -> tuple[str, tuple[str, ...]]:
    """(the url of a group or array without a trailing slash, the metadata objects to look for there), from that
    url or the one of its `zarr.json`, `.zattrs`, `.zgroup` or `.zarray`."""
    url = url.rstrip("/")
    base, _, last = url.rpartition("/")
    return (base, SUFFIXES[last]) if last in SUFFIXES else (url, PROBES)


def _node(io: IO, url: str, probes: tuple[str, ...], what: str) -> _Node:
    """The Zarr node at `url`, by the first of the metadata objects `probes` that it has."""
    for name in probes:
        doc = _json(io, f"{url}/{name}")
        if doc is None:
            continue
        version = 3 if name == "zarr.json" else 2
        if name != ".zattrs" and doc.get("zarr_format") != version:
            raise ValueError(f"{url}/{name}: zarr_format {doc.get('zarr_format')!r}, not {version}")
        if version == 3:
            attrs = doc.get("attributes")
            return _Node(url, 3, doc.get("node_type") == "array", doc, attrs if isinstance(attrs, dict) else {})
        return _Node(url, 2, name == ".zarray", *((doc, {}) if name == ".zarray" else ({}, doc)))
    raise FileNotFoundError(f"{' and '.join(f'{url}/{name}' for name in probes)} not found (HTTP 404): {what} must "
                            f"be {IMAGE}. A Zarr v2 group is found by its .zattrs, which holds the multiscales")


def _multiscale(io: IO, node: _Node) -> tuple[dict, dict, list[dict]]:
    """(the mapping that holds `multiscales` and `omero`, its first multiscale, that one's datasets) of an image
    group: `attributes.ome` of a `zarr.json`, the `.zattrs` itself of a Zarr v2 group."""
    ome = node.attrs.get("ome") if node.version == 3 else node.attrs
    key = "attributes.ome" if node.version == 3 else "its"
    if node.is_array or not isinstance(ome, dict) or not _dicts(ome.get("multiscales")):
        found = sorted(str(k)[:40] for k in (ome if isinstance(ome, dict) else node.attrs))[:20]
        classes = _class_names(node.attrs)
        offer = (f". It is a CellMap annotation crop: bind one of its images, {node.url}/all (every class in one "
                 f"array of class ids) or {node.url}/<class>. {_survey(io, node, classes)}" if classes else "")
        raise ValueError(f"{node.doc} ({'an array' if node.is_array else 'a group'}) has no "
                         f"{'attributes.ome.' if node.version == 3 else ''}multiscales (found "
                         f"{key if isinstance(ome, dict) else 'attributes'} keys {found}): the url must be one "
                         f"OME-Zarr image, not a plate, a well, a labels group or a group of images{offer}")
    ms = _dicts(ome["multiscales"])[0]
    datasets = [d for d in _dicts(ms.get("datasets")) if isinstance(d.get("path"), str)]
    if not datasets:
        raise ValueError(f"{node.doc}: its first multiscale lists no datasets")
    return ome, ms, datasets


def _offers(group: str, datasets: list[dict]) -> str:
    return f"The levels of {group} are " + "; ".join(
        f"{i}: path {d['path']!r}, coordinateTransformations {json.dumps(d.get('coordinateTransformations'))}"
        for i, d in enumerate(datasets[:100]))


def _open_level(io: IO, url: str, number: object, what: str, read: bool, like: _Level | None = None) -> _Level:
    """The level of the image at `url`. `number` is its index in the image's multiscales datasets; None: the level
    array `url` names, or of an image group the first level with the scale of `like` (the grid), or the first.
    `read`: whether its voxels will be read, so that its storage has to be one this snippet reads."""
    base, probes = _strip(url)
    node = _node(io, base, probes, what)
    path: str | None = None
    if node.is_array:
        above, _, path = base.rpartition("/")
        if number is not None:
            raise ValueError(f"{node.doc} is a level array and params.level is set ({number!r}): bind the image "
                             f"group that names it as a level ({above} when it is the directory above) to choose "
                             "a level by index, or leave params.level out to read this array")
        node = _node(io, above, node.group_doc(), f"the image group above the level array {base}, as {what},")
    group = node.url
    ome, ms, datasets = _multiscale(io, node)
    axes, units = _axes(ms.get("axes"), node.doc)
    upper = ms.get("coordinateTransformations")
    levels = [(d["path"], _transform(len(axes), [d.get("coordinateTransformations"), upper])) for d in datasets]
    if path is not None:
        found = [i for i, d in enumerate(datasets) if d["path"].strip("/") == path]
        if not found:
            raise ValueError(f"{what} {group}/{path} is an array that the multiscales of {node.doc} do not name. "
                             f"{_offers(group, datasets)}")
        number = found[0]
    elif number is None:
        number = _like(axes, units, levels, like) if like is not None else 0
    if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < len(datasets):
        raise ValueError(f"params.level must be an index from 0 to {len(datasets) - 1} into the levels of "
                         f"{group}, got {number!r}. {_offers(group, datasets)}")
    dataset = datasets[number]
    level_url = f"{group}/{dataset['path'].strip('/')}"
    name = "zarr.json" if node.version == 3 else ".zarray"
    array = _json(io, f"{level_url}/{name}")
    if array is None:
        raise FileNotFoundError(f"{level_url}/{name} not found (HTTP 404): the multiscales of {node.doc} name "
                                f"this level, but it is no Zarr v{node.version} array")
    if array.get("zarr_format") != node.version or (node.version == 3 and array.get("node_type") != "array"):
        raise ValueError(f"{level_url}/{name}: zarr_format {array.get('zarr_format')!r}, node_type "
                         f"{array.get('node_type')!r}; a level of {node.doc} must be a Zarr v{node.version} array")
    shape = _ints(array.get("shape"))
    if not shape or min(shape) < 0:
        raise ValueError(f"{level_url}/{name}: shape {array.get('shape')!r}")
    if len(shape) != len(axes):
        raise ValueError(f"{level_url}/{name} has shape {list(shape)}, the multiscales of {node.doc} name "
                         f"{len(axes)} axes ({axes})")
    names = array.get("dimension_names")
    if isinstance(names, list) and all(isinstance(n, str) for n in names):
        lower = [n.lower() for n in names]
        if lower != list(axes) and sorted(lower) == sorted(axes):
            raise ValueError(f"{level_url}/{name} dimension_names {lower} contradict the order of the "
                             f"multiscales axes {list(axes)} of {node.doc}")
    own = array.get("attributes")
    counts = (_annotation(own if isinstance(own, dict) else {}) or {}).get("complement_counts")
    return _Level(level_url, group, node.version, shape, axes, units, levels[number][1], levels, ome,
                  _Storage(array, level_url, shape, node.version) if read else None, _annotation(node.attrs),
                  counts if isinstance(counts, dict) else None)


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
                             "or leave it out and the level of the grid's scale is read when the image has one; "
                             f"for the grid, the url of its level array, <grid image>/<path>). {choices}")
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

    for k, span in enumerate(spans):
        if any(hi <= 0 or lo >= size[i] for (lo, hi), i in zip(span, spatial)):
            raise ValueError(f"{said(k)} lies wholly outside params.grid {grid.url} ({grid.axes} "
                             f"{list(grid.shape)}): it is no part of that image. {levels[k].describe_levels()}. "
                             f"{grid.describe_levels()}")
    for k, span in enumerate(spans):
        for j in range(k):
            if all(lo < other_hi and other_lo < hi for (lo, hi), (other_lo, other_hi) in zip(span, spans[j])):
                raise ValueError(f"{said(j)} and {said(k)} overlap on params.grid {grid.url}: several urls are "
                                 "one array only where no two of them hold the same voxel. Bind each in its own "
                                 "entry, or leave one out")


def _annotation(attrs: dict) -> dict | None:
    """`cellmap.annotation` of a node's attributes; None when it has none."""
    cellmap = attrs.get("cellmap")
    found = cellmap.get("annotation") if isinstance(cellmap, dict) else None
    return found if isinstance(found, dict) else None


def _class_names(attrs: dict) -> list[str]:
    """The classes a CellMap crop group's attributes name (`cellmap.annotation.class_names`); [] when it is
    none."""
    names = (_annotation(attrs) or {}).get("class_names")
    return [n for n in names if isinstance(n, str) and n] if isinstance(names, list) else []


def _values(listed: object) -> str:
    """A mapping of names to whole numbers (an encoding, the counts) as 'absent 0, present 1, unknown 255'."""
    items = listed.items() if isinstance(listed, dict) else []
    return ", ".join(f"{str(k)[:40]} {v}" for k, v in list(items)[:20]
                     if isinstance(v, int) and not isinstance(v, bool))


def _encoding(annotation: dict) -> str:
    """What a class image's `cellmap.annotation` says its values mean: 'semantic_segmentation, encoding absent 0,
    present 1, unknown 255'."""
    kind = annotation.get("annotation_type")
    kind = kind if isinstance(kind, dict) else {}
    said = f"annotation_type {str(kind.get('type'))[:60]}, encoding {_values(kind.get('encoding')) or 'not stated'}"
    if kind.get("type") == "instance_segmentation":
        said += " (every other value is an instance id)"
    return said


def _counted(counts: dict | None, path: str, shape: tuple[int, ...]) -> str:
    """What a level array says about its voxels: their number, and how many have each encoded value
    (`complement_counts`, as the file states them: this reader does not count)."""
    voxels = int(np.prod(shape, dtype=object))
    said = _values(counts)
    if not said:
        return f"level {path!r} has {voxels} voxels and states no complement_counts"
    stated = [v for v in (counts or {}).values() if isinstance(v, int) and not isinstance(v, bool)]
    return (f"level {path!r} has {voxels} voxels, complement_counts {said}, which leaves {voxels - sum(stated)} "
            "voxels of other values")


def _said_class(io: IO, level: _Level) -> str:
    """For the error of a class that does not fit: what the image of `level` offers as a CellMap annotation."""
    path = level.url.rpartition("/")[2]
    probes = ("zarr.json",) if level.version == 3 else (".zattrs",)
    if level.annotation is None:
        crop = level.group.rpartition("/")[0]
        try:
            classes = _class_names(_node(io, crop, probes, "the crop group").attrs)
        except Exception:       # the error being written is the one to report
            classes = []
        offer = (f"; the crop group {crop} names the classes {[n[:40] for n in classes[:CLASSES]]}, each an image "
                 f"group {crop}/<class> with a class_name of its own" if classes else "")
        return (f"{level.doc} has no cellmap.annotation in its attributes: it is not the image of one "
                f"CellMap class (the 'all' image of a crop holds every class as class ids){offer}")
    counts = level.counts
    if level.version == 2:      # a Zarr v2 array keeps its attributes in an object of their own
        try:
            counts = (_annotation(_json(io, f"{level.url}/.zattrs") or {}) or {}).get("complement_counts")
        except Exception:
            counts = None
    return (f"{level.doc} cellmap.annotation says class_name "
            f"{str(level.annotation.get('class_name'))[:80]!r}, {_encoding(level.annotation)}; "
            f"{_counted(counts if isinstance(counts, dict) else None, path, level.shape)}")


def _survey(io: IO, crop: _Node, classes: list[str]) -> str:
    """For the error of a url that is a CellMap crop group: what each of its class images offers, from the class
    image's metadata and that of its first level. Classes that are absent in every voxel are named together."""
    offered: list[str] = []
    empty: dict[str, list[str]] = {}                # 'what an empty class says' -> the classes that say it
    unread: list[str] = []
    for name in classes[:CLASSES]:
        try:
            node = _node(io, f"{crop.url}/{name}", crop.group_doc(), "a class image")
            annotation = _annotation(node.attrs)
            ome = node.attrs.get("ome") if node.version == 3 else node.attrs
            paths = [d.get("path") for ms in _dicts(ome.get("multiscales") if isinstance(ome, dict) else None)
                     for d in _dicts(ms.get("datasets"))]
            if annotation is None or not paths or not isinstance(paths[0], str):
                unread.append(name[:40])
                continue
            path = paths[0].strip("/")
            if node.version == 3:
                array = _json(io, f"{node.url}/{path}/zarr.json") or {}
                own = array.get("attributes")
            else:
                array = _json(io, f"{node.url}/{path}/.zarray") or {}
                own = _json(io, f"{node.url}/{path}/.zattrs")
            shape = _ints(array.get("shape"))
            counts = (_annotation(own if isinstance(own, dict) else {}) or {}).get("complement_counts")
            counts = counts if isinstance(counts, dict) else None
        except Exception:       # the error being written is the one to report; an image that cannot be read is named
            unread.append(name[:40])
            continue
        voxels = int(np.prod(shape, dtype=object))
        if counts is not None and shape and counts.get("absent") == voxels:
            empty.setdefault(f"{_encoding(annotation)}; level {path!r}", []).append(name[:40])
        else:
            offered.append(f"{name[:40]!r}: {_encoding(annotation)}; {_counted(counts, path, shape)}")
    said = [f"Of its {len(classes)} classes (cellmap.annotation.class_names"
            + (f", the first {CLASSES} looked at" if len(classes) > CLASSES else "") + "), "
            + (f"{len(offered)} have voxels that are not absent at their first level: " + ". ".join(offered)
               if offered else "none has a voxel that is not absent at its first level")]
    said += [f"Absent in every voxel (complement_counts.absent is the level's voxel count; {kind}): {names}"
             for kind, names in empty.items()]
    if unread:
        said.append("Not read as a class image (no metadata object with cellmap.annotation and multiscales): "
                    f"{unread}")
    return ". ".join(said)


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
                      if any(labels) else f". {level.doc} names no channels (omero.channels)")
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
        raise ValueError("params.grid must be the url of an OME-Zarr image group (its first level is the "
                         f"grid) or of one of its level arrays (<image>/s0), got {grid_url!r}")
    if grid_url is None and len(src.urls) > 1:
        raise ValueError(f"{NAME} got {len(src.urls)} urls and no params.grid: several images are one array only "
                         "on the grid of another image, where each is placed by its translation. Set params.grid "
                         "to the image they are crops of (normally the raw), or bind one url per entry")
    grid = _open_level(io, grid_url, None, "params.grid", read=False) if grid_url is not None else None
    levels = [_open_level(io, url, src.params.get("level"), "the url", read=True, like=grid) for url in src.urls]
    wanted = src.params.get("class_name")
    if wanted is not None and (not isinstance(wanted, str) or any(lv.class_name() != wanted for lv in levels)):
        raise ValueError(f"params.class_name {wanted!r} is not the CellMap class of "
                         f"{'the url' if len(levels) == 1 else 'every url'}: "
                         + ". ".join(_said_class(io, lv) for lv in levels))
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
