"""One Zarr v3 array at a plain HTTP(S) URL: an array that stands alone, with no OME-Zarr image group above it.

The URL is the array's directory or its `zarr.json` object (`zarr_format` 3, `node_type` array). Everything is read
from that one document. The axes are its `dimension_names`, in any stored order (TensorStore writes x, y, z and
x, y, z, t); the array is presented in the harness's order, c z y x, whatever the stored one. The harness has no
time axis, so `params.t` picks one timepoint; `params.c` picks one channel the same way. The voxel size is
`attributes.dimension_units`, TensorStore's convention of one string per axis with a number and a unit
(`"406 nm"`). The chunk grid is regular, with chunks stored one object each or in shards (`sharding_indexed`), of
which only the index and the inner chunks under the region asked for are read, by range. Chunk keys are derived
from the metadata, so a store with no directory index (a GCS or S3 bucket over https) works; a chunk object the
server answers 404 for, and an inner chunk its shard's index marks as missing, were never written and read as
`fill_value`.
"""
import json
import re
import zlib
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr3-array-http-i714"
STORED_AXES = "tczyx"                            # the axis names an array may have
SHOWN_AXES = "czyx"                              # the order the array is presented in
CACHE_BYTES = 256 << 20                          # decoded (inner) chunks kept per array (most recently used)
NM_PER_UNIT = {"pm": 1e-3, "picometer": 1e-3, "a": 0.1, "å": 0.1, "angstrom": 0.1, "nm": 1.0, "nanometer": 1.0,
               "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "micrometer": 1e3, "mm": 1e6, "millimeter": 1e6,
               "cm": 1e7, "centimeter": 1e7, "m": 1e9, "meter": 1e9}     # the length units read, lower case
UNIT = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)?\s*(\S*)\s*")   # "406 nm", "4e-9 m", "nm"
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself
MISSING = 2 ** 64 - 1                            # offset and length of an inner chunk a shard does not hold
T = TypeVar("T")


def _crc_table() -> list[int]:
    table = []
    for n in range(256):
        for _ in range(8):
            n = (n >> 1) ^ 0x82F63B78 if n & 1 else n >> 1
        table.append(n)
    return table


CRC_TABLE = _crc_table()


def _crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli), which Zarr v3's `crc32c` codec appends; no allowed dependency computes it."""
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
        self._unpack: list[Callable[[bytes], bytes]] = []       # bytes -> bytes, in decoding order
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
                self._unpack.insert(0, lambda b: bytes(imagecodecs.blosc_decode(b)))
            elif name == "zstd" and stored is not None:
                self._unpack.insert(0, lambda b: bytes(imagecodecs.zstd_decode(b)))
            elif name == "gzip" and stored is not None:
                self._unpack.insert(0, lambda b: zlib.decompress(b, 31))
            elif name == "crc32c" and stored is not None:
                self._unpack.insert(0, lambda b: _checked(b, where))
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
            data = unpack(data)
        if len(data) != int(np.prod(shape)) * self._stored.itemsize:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {self._stored} chunk of {shape} holds "
                             f"{int(np.prod(shape)) * self._stored.itemsize}")
        for order in self._orders:                              # the shape as the bytes codec saw it
            shape = tuple(shape[i] for i in order)
        chunk = np.frombuffer(data, self._stored).reshape(shape)
        for order in reversed(self._orders):
            chunk = chunk.transpose(np.argsort(order))
        return chunk.astype(self._stored.newbyteorder("="), copy=False)


class _Meta:
    """The array's `zarr.json`: its shape, dtype, chunk grid, chunk keys, codecs, axis names and units."""

    def __init__(self, url: str, meta: dict):
        self.url = url
        if meta.get("data_type") not in DTYPES:
            raise ValueError(f"{url}: data_type {meta.get('data_type')!r} is not one of {', '.join(DTYPES)}")
        self.dtype = np.dtype(meta["data_type"])
        self.shape = _ints(meta.get("shape"))
        rank = len(self.shape)
        grid = meta.get("chunk_grid") if isinstance(meta.get("chunk_grid"), dict) else {}
        if grid.get("name") != "regular":
            raise ValueError(f"{url}: chunk_grid {meta.get('chunk_grid')!r} is not a regular grid")
        self.chunks = _ints((grid.get("configuration") or {}).get("chunk_shape"))
        if not rank or len(self.chunks) != rank or min(self.chunks) < 1:
            raise ValueError(f"{url}: shape {meta.get('shape')!r} with chunk_shape {self.chunks}")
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
        self.names = meta.get("dimension_names")
        attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
        self.units = attrs.get("dimension_units")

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


class _Zarr3Array:
    def __init__(self, io: IO, meta: _Meta, axes: str, voxel_nm: dict[str, float] | None, pins: dict[str, int]):
        self._io, self._m, self._stored_axes = io, meta, axes
        self._pins = pins                           # stored axis -> its one index
        size, unit = dict(zip(axes, meta.shape)), dict(zip(axes, meta.unit))
        self.axes = "".join(a for a in SHOWN_AXES if a in axes and a not in pins)
        self.shape: tuple[int, ...] = tuple(size[a] for a in self.axes)
        self.dtype = meta.dtype
        self.access = "plane" if all(unit[a] >= size[a] for a in "yx") else "chunk"
        voxel = {a: voxel_nm[a] for a in self.axes if a in "zyx"} if voxel_nm else None
        self.voxel_size_nm: dict[str, float] | None = voxel or None
        self._indexes: dict[tuple[int, ...], np.ndarray | None] = {}    # shard -> its index, None: no such object
        self._absent: set[tuple[int, ...]] = set()                      # units that were never written
        self._cache: dict[tuple[int, ...], np.ndarray] = {}             # decoded units, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [self._pins[a] if a in self._pins else region.get(a, slice(None)) for a in self._stored_axes]
        block = self._select(sels)
        left = [a for a, s in zip(self._stored_axes, sels) if isinstance(s, slice)]     # the block's axes, as stored
        return np.ascontiguousarray(block.transpose([left.index(a) for a in SHOWN_AXES if a in left]))

    def _select(self, sels: list[int | slice]) -> np.ndarray:
        """numpy-style selection of the stored array, one int or slice per stored axis; an int drops its axis."""
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._m.shape)]  # an int out of range raises IndexError, like numpy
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
        """Voxels [lo, hi) of the stored array; what was never written is fill_value."""
        unit_shape = self._m.unit
        out = np.full([h - l for l, h in zip(lo, hi)], self._m.fill, self.dtype)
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
        return out

    def _unit(self, uidx: tuple[int, ...]) -> np.ndarray | None:
        """The decoded chunk (unsharded) or inner chunk (sharded) at position `uidx` of the grid of such units, or
        None when it was never written."""
        if uidx in self._absent:
            return None
        if uidx in self._cache:
            self._cache[uidx] = self._cache.pop(uidx)       # most recently used last
            return self._cache[uidx]
        data, where = self._stored(uidx)
        if data is None:
            self._absent.add(uidx)
            return None
        unit = self._m.chain.decode(data, self._m.unit, where)
        self._cache[uidx] = unit
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return unit

    def _stored(self, uidx: tuple[int, ...]) -> tuple[bytes | None, str]:
        """(the encoded bytes of unit `uidx` or None when the store does not hold it, what to call it in an error)."""
        meta = self._m
        if not meta.sharded:
            url = meta.key(uidx)
            return _read(self._io, url, lambda fh: fh.read()), url
        shard = tuple(k // p for k, p in zip(uidx, meta.per_shard))
        inner = tuple(k % p for k, p in zip(uidx, meta.per_shard))
        url = meta.key(shard)
        if shard not in self._indexes:
            self._indexes[shard] = _read(self._io, url, lambda fh: _shard_index(fh, meta, url))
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


def _range(fh: BinaryIO, offset: int, count: int, where: str) -> bytes:
    fh.seek(offset)
    data = fh.read(count)
    if len(data) != count:
        raise ValueError(f"{where}: the shard ends after {len(data)} of these {count} bytes")
    return data


def _shard_index(fh: BinaryIO, meta: _Meta, url: str) -> np.ndarray:
    """The index of the shard open as `fh`: (offset, length) in bytes of each inner chunk, in C order."""
    size, count = fh.seek(0, 2), meta.index_bytes
    if size < count:
        raise ValueError(f"{url}: {size} bytes are too few for a shard index of {count}")
    data = _range(fh, size - count if meta.index_at_end else 0, count, f"{url} shard index")
    if meta.index_crc:
        data = _checked(data, f"{url} shard index")
    index = np.frombuffer(data, meta.index_dtype).reshape(*meta.per_shard, 2)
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


def _ints(listed: object) -> tuple[int, ...]:
    """A shape from metadata; () when it is not a list of whole numbers that are not negative."""
    if not isinstance(listed, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0
                                               for n in listed):
        return ()
    return tuple(listed)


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


def _array(io: IO, url: str) -> _Meta:
    """The array at `url`, which is its directory or its `zarr.json`."""
    url = url.rstrip("/")
    url = url[:-len("/zarr.json")] if url.endswith("/zarr.json") else url
    data = _read(io, f"{url}/zarr.json", lambda fh: fh.read())
    if data is None:
        raise FileNotFoundError(f"{url}/zarr.json not found (HTTP 404): the url must be a Zarr v3 array, as its "
                                "directory or its zarr.json; a Zarr v2 array (.zarray) has no zarr.json and is "
                                "not read by this snippet")
    meta = json.loads(data)
    if not isinstance(meta, dict):
        raise ValueError(f"{url}/zarr.json is not a JSON object")
    if meta.get("zarr_format") != 3:
        raise ValueError(f"{url}/zarr.json: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v3")
    if meta.get("node_type") != "array":
        raise ValueError(f"{url}/zarr.json: node_type {meta.get('node_type')!r}, this snippet reads one array: "
                         f"bind an array's own directory or zarr.json{_members(meta)}")
    return _Meta(url, meta)


def _members(group: dict) -> str:
    """What a group's `zarr.json` says of the arrays below it, for the error that refuses the group."""
    attrs = group.get("attributes") if isinstance(group.get("attributes"), dict) else {}
    found: list[str] = []
    consolidated = group.get("consolidated_metadata")
    nodes = consolidated.get("metadata") if isinstance(consolidated, dict) else None
    for path, node in nodes.items() if isinstance(nodes, dict) else []:
        if isinstance(node, dict) and node.get("node_type") == "array":
            found.append(f"{path} ({node.get('data_type')} {node.get('shape')}, dimension_names "
                         f"{node.get('dimension_names')})")
    ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
    for ms in ome.get("multiscales") if isinstance(ome.get("multiscales"), list) else []:
        listed = ms.get("datasets") if isinstance(ms, dict) else None
        for d in listed if isinstance(listed, list) else []:
            if isinstance(d, dict) and isinstance(d.get("path"), str):
                found.append(f"{d['path']} (a multiscales level, which an OME-Zarr 0.5 snippet reads with the "
                             "group's axes and scale)")
    if not found:
        return f". The group names no arrays (attributes keys {sorted(attrs)}, no consolidated metadata)"
    return ". The group names the arrays " + "; ".join(found[:50]) + (" ..." if len(found) > 50 else "")


def _axes(params: dict, meta: _Meta) -> str:
    """The axis letters in stored order: `params.axes`, otherwise the array's `dimension_names`."""
    rank, given = len(meta.shape), params.get("axes")

    def fits(names: object) -> bool:
        return (isinstance(names, (list, str)) and len(names) == rank and len(set(names)) == rank
                and all(n in tuple(STORED_AXES) for n in names) and {"y", "x"} <= set(names))

    says = f"dimension_names {meta.names!r} for its shape {list(meta.shape)}"
    if given is not None:
        if not isinstance(given, str) or not fits(given):
            raise ValueError(f"params.axes must name the {rank} axes of {meta.url} in stored order, distinct "
                             f"letters from t, c, z, y, x with y and x among them, got {given!r}. The array has "
                             f"{says}")
        return given
    names = [n.strip().lower() if isinstance(n, str) else n for n in meta.names] \
        if isinstance(meta.names, list) else meta.names
    if not fits(names):
        raise ValueError(f"{meta.url}/zarr.json has {says}, which are not {rank} distinct names from t, c, z, y, x "
                         "with y and x among them: set params.axes to the stored order of the axes in those "
                         "letters (with a reason in the binding)")
    return "".join(names)


def _voxel_nm(axes: str, units: object) -> dict[str, float] | None:
    """nm per voxel on each spatial axis from `attributes.dimension_units`, one string per axis with a number and
    a unit ("406 nm"; a unit alone counts once); None when a spatial axis has no positive length there."""
    if not isinstance(units, list) or len(units) != len(axes):
        return None
    voxel: dict[str, float] = {}
    for axis, text in zip(axes, units):
        if axis not in "zyx":
            continue
        found = UNIT.fullmatch(text) if isinstance(text, str) else None
        factor = NM_PER_UNIT.get(found.group(2).lower()) if found else None
        if factor is None:
            return None
        voxel[axis] = float(found.group(1) or 1) * factor
    return voxel if all(v > 0 and np.isfinite(v) for v in voxel.values()) else None


def _index(params: dict, key: str, axes: str, meta: _Meta) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    layout = f"stored axes {axes}, shape {list(meta.shape)}, dimension_units {meta.units!r}"
    if key not in axes:
        raise ValueError(f"params.{key} is set but {meta.url} has no {key} axis ({layout})")
    n = meta.shape[axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {meta.url} "
                         f"({layout}), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one Zarr v3 array, got {len(src.urls)} urls")
    meta = _array(io, src.urls[0])
    axes = _axes(src.params, meta)
    pins = {a: i for a in "tc" for i in [_index(src.params, a, axes, meta)] if i is not None}
    if "t" in axes and "t" not in pins:
        count = meta.shape[axes.index("t")]
        if count != 1:
            raise ValueError(f"{meta.url} has {count} timepoints (stored axes {axes}, shape {list(meta.shape)}, "
                             f"dimension_units {meta.units!r}); set params.t to the one to read, from 0 to "
                             f"{count - 1} (with a reason in the binding)")
        pins["t"] = 0
    return _Zarr3Array(io, meta, axes, _voxel_nm(axes, meta.units), pins)
