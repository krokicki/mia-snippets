"""One Zarr v3 array that stands alone, with no OME-Zarr image group above it, stored as the members of a zip.

The url names the array's `zarr.json` member (`zarr_format` 3, `node_type` array): `<zip url>::zarr.json` for an
array that is the zip's root, `<zip url>::<array dir>/zarr.json` for one in a directory of it; the bare zip url,
`<zip url>::` and `<zip url>::<array dir>` open the same arrays. Everything is read from that one document and the
zip's directory. The axes are `params.axes` or, without it, the array's `dimension_names`; the array is presented in
the harness's order, c z y x, whatever the stored one. The harness has no time axis, so `params.t` picks one
timepoint; `params.c` picks one channel the same way. The chunk grid is regular, with chunks stored one member each
or in shards (`sharding_indexed`), of which only the index and the inner chunks under the region asked for are read,
by range inside the stored member. A chunk or shard the zip has no member for, and an inner chunk its shard's index
marks as missing, were never written and read as `fill_value`.
"""
import json
import zlib
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "zarr3-zip-array-i1048"
STORED_AXES = "tczyx"                            # the letters an axis may have
SHOWN_AXES = "czyx"                              # the order the array is presented in
CACHE_BYTES = 256 << 20                          # decoded (inner) chunks kept per array (most recently used)
FILES = 8                                        # chunk members kept open per array
INDEXES = 64                                     # shard indexes kept per array
LISTED = 100                                     # nodes of the zip an error lists at most
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself
MISSING = 2 ** 64 - 1                            # offset and length of an inner chunk a shard does not hold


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
    """`data` without the little-endian CRC-32C in its 4 last bytes, which must be that of the rest."""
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
            try:
                data = unpack(data)
            except ValueError:                                  # a checksum that does not match: it names the place
                raise
            except Exception as e:                              # a decoder's own error: bytes that are not its format
                raise ValueError(f"{where}: its {len(data)} bytes cannot be decoded ({type(e).__name__}: {e}): "
                                 "they are not what this codec writes, so the member is damaged where it is "
                                 "served, or zarr.json names another codec than the one used") from e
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
    """The array's `zarr.json`: its shape, dtype, chunk grid, chunk keys, codecs and axis names."""

    def __init__(self, where: str, meta: dict):
        self.where = where                          # the zarr.json member's url, for errors
        if meta.get("data_type") not in DTYPES:
            raise ValueError(f"{where}: data_type {meta.get('data_type')!r} is not one of {', '.join(DTYPES)}")
        self.dtype = np.dtype(meta["data_type"])
        self.shape = _ints(meta.get("shape"))
        rank = len(self.shape)
        grid = meta.get("chunk_grid") if isinstance(meta.get("chunk_grid"), dict) else {}
        if grid.get("name") != "regular":
            raise ValueError(f"{where}: chunk_grid {meta.get('chunk_grid')!r} is not a regular grid")
        self.chunks = _ints((grid.get("configuration") or {}).get("chunk_shape"))
        if not rank or len(self.chunks) != rank or min(self.chunks) < 1:
            raise ValueError(f"{where}: shape {meta.get('shape')!r} with chunk_shape {self.chunks}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{where}: storage_transformers {meta['storage_transformers']!r} are not read")
        encoding = meta.get("chunk_key_encoding") if isinstance(meta.get("chunk_key_encoding"), dict) else {}
        kind = encoding.get("name", "default")
        if kind not in ("default", "v2"):
            raise ValueError(f"{where}: chunk_key_encoding {meta.get('chunk_key_encoding')!r} is not default or v2")
        separator = (encoding.get("configuration") or {}).get("separator", "/" if kind == "default" else ".")
        if separator not in ("/", "."):
            raise ValueError(f"{where}: chunk key separator {separator!r}")
        self._prefix, self._separator = ["c"] if kind == "default" else [], separator
        self.fill = _fill(meta.get("fill_value"), self.dtype, where)
        self.names = meta.get("dimension_names")

        codecs = meta.get("codecs")
        outer = [_named(c, where) for c in codecs] if isinstance(codecs, list) else []
        self.sharded = any(name == "sharding_indexed" for name, _ in outer)
        self.per_shard: tuple[int, ...] = (1,) * rank
        if not self.sharded:
            self.unit = self.chunks                 # what one read decodes: a chunk, or a shard's inner chunk
            self.chain = _Chain(codecs, self.dtype, rank, where)
            return
        if len(outer) != 1:
            raise ValueError(f"{where}: sharding_indexed with other codecs around it ({[n for n, _ in outer]}) is "
                             "not read; this snippet reads a sharding_indexed that is the array's only codec")
        conf = outer[0][1]
        self.unit = _ints(conf.get("chunk_shape"))
        if len(self.unit) != rank or min(self.unit) < 1 or any(c % u for c, u in zip(self.chunks, self.unit)):
            raise ValueError(f"{where}: inner chunk_shape {self.unit} does not divide the shards' {self.chunks}")
        self.per_shard = tuple(c // u for c, u in zip(self.chunks, self.unit))
        self.chain = _Chain(conf.get("codecs"), self.dtype, rank, where)
        listed = conf.get("index_codecs")
        index = [_named(c, where) for c in listed] if isinstance(listed, list) else []
        if [name for name, _ in index] not in (["bytes"], ["bytes", "crc32c"]):
            raise ValueError(f"{where}: index_codecs {listed!r} are not [bytes] or [bytes, crc32c]")
        endian = index[0][1].get("endian", "little")
        if endian not in ("little", "big"):
            raise ValueError(f"{where}: index bytes codec endian {endian!r}")
        self.index_dtype = np.dtype("<u8" if endian == "little" else ">u8")
        self.index_crc = len(index) == 2
        self.index_bytes = 16 * int(np.prod(self.per_shard)) + 4 * self.index_crc
        if conf.get("index_location", "end") not in ("start", "end"):
            raise ValueError(f"{where}: index_location {conf.get('index_location')!r}")
        self.index_at_end = conf.get("index_location", "end") == "end"

    def key(self, cidx: tuple[int, ...]) -> str:
        """The name, below the array's directory, of the chunk (or shard) member at grid position `cidx`."""
        return self._separator.join(self._prefix + [str(k) for k in cidx])

    def layout(self) -> str:
        """What the array is, as an error about its axes shows it."""
        inner = f" in shards of {list(self.chunks)}" if self.sharded else ""
        return (f"shape {list(self.shape)} {self.dtype.name}, chunks {list(self.unit)}{inner}, dimension_names "
                f"{self.names!r}")


class _Store:
    """The zip and the array's place in it: which node the url names, and which chunk members exist."""

    def __init__(self, io: IO, url: str):
        self._io = io
        path = url.find("/", url.find("://") + 3)   # "::" in the path, not in an IPv6 host
        cut = url.find("::", path) if path >= 0 else -1
        self.zip_url, member = (url, "") if cut < 0 else (url[:cut], url[cut + 2:])
        member = member.strip("/")
        if member == "zarr.json" or member.endswith("/zarr.json"):
            member = member[:-len("zarr.json")].rstrip("/")
        self._under = f"{member}/" if member else ""            # what the array's member names follow
        self.where = f"{self.zip_url}::{self._under}zarr.json"
        names = set(io.list(self.zip_url))
        if f"{self._under}zarr.json" not in names:
            v2 = sorted(n for n in names if n == ".zarray" or n.endswith("/.zarray"))
            raise FileNotFoundError(
                f"{url}: the url must name one Zarr v3 array of the zip, as its zarr.json member (<zip url>::zarr.json "
                f"for an array at the zip's root, <zip url>::<array dir>/zarr.json otherwise); {self._under}zarr.json "
                f"is not a member. {_offered(names, '')}"
                + (f". The zip has Zarr v2 arrays, which this snippet does not read: {_some(v2)}" if v2 else ""))
        doc = json.loads(self.read_whole("zarr.json"))
        if not isinstance(doc, dict):
            raise ValueError(f"{self.where} is not a JSON object")
        if doc.get("zarr_format") != 3:
            raise ValueError(f"{self.where}: zarr_format {doc.get('zarr_format')!r}, this snippet reads Zarr v3")
        if doc.get("node_type") != "array":
            attrs = doc.get("attributes") if isinstance(doc.get("attributes"), dict) else {}
            raise ValueError(
                f"{self.where}: node_type {doc.get('node_type')!r}, this snippet reads one array: bind an array's own "
                f"zarr.json. {_offered(names, self._under)}. The group's attributes have the keys {sorted(attrs)}"
                " (ome or multiscales: an OME-Zarr image, whose level arrays an OME-Zarr reader takes with the "
                "group's axes and scale)")
        self.doc = doc
        self.members = {n[len(self._under):] for n in names if n.startswith(self._under)}
        self._files: dict[str, tuple[BinaryIO, int]] = {}       # chunk member -> (file, length), oldest first

    def url(self, key: str) -> str:
        return f"{self.zip_url}::{self._under}{key}"

    def file(self, key: str) -> tuple[BinaryIO, int]:
        """The member `key` of the array, open for range reads (staged whole when the zip deflates it), and its
        length. The last FILES of them stay open: opening a member asks for its local header."""
        if key in self._files:
            self._files[key] = self._files.pop(key)             # most recently used last
            return self._files[key]
        try:
            fh = self._io.open(self.url(key))
        except NeedsFetch:
            fh = open(self._io.fetch(self.url(key)), "rb")
        self._files[key] = fh, fh.seek(0, 2)
        while len(self._files) > FILES:
            self._files.pop(next(iter(self._files)))[0].close()
        return self._files[key]

    def read_whole(self, key: str) -> bytes:
        """All of the member `key`: by range when the zip stores it, staged when it is deflated."""
        try:
            with self._io.open(self.url(key)) as fh:
                return fh.read()
        except NeedsFetch:
            return self._io.fetch(self.url(key)).read_bytes()


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", ... ({len(names)} in all)" if len(names) > LISTED else "")


def _offered(names: set[str], under: str) -> str:
    """The Zarr v3 nodes of the zip below the directory `under` that have no node below them: its arrays, as a
    rule, each named by the zarr.json member a url takes."""
    nodes = {n[:-len("zarr.json")] for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
    leaves = sorted(f"{n}zarr.json" for n in nodes
                    if n.startswith(under) and n != under and not any(o != n and o.startswith(n) for o in nodes))
    if under == "" and nodes == {""}:
        leaves = ["zarr.json"]
    place = f"below {under}" if under else "in this zip"
    if not leaves:
        return f"There is no Zarr v3 node (a zarr.json member) {place}"
    return f"Zarr v3 nodes {place} with no node below them (its arrays, as a rule): {_some(leaves)}"


class _ZipZarr3Array:
    """The stored array with its pinned axes (one timepoint, one channel) fixed, presented in the order c z y x."""

    def __init__(self, store: _Store, meta: _Meta, axes: str, pins: dict[str, int]):
        self._store, self._m, self._stored_axes = store, meta, axes
        self._pins = pins                           # stored axis -> its one index
        size, unit = dict(zip(axes, meta.shape)), dict(zip(axes, meta.unit))
        self.axes = "".join(a for a in SHOWN_AXES if a in axes and a not in pins)
        self.shape: tuple[int, ...] = tuple(size[a] for a in self.axes)
        self.dtype = meta.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # a plain Zarr v3 array states none
        self.access = "plane" if all(unit[a] >= size[a] for a in "yx") else "chunk"
        self._indexes: dict[str, np.ndarray] = {}               # shard member -> its index, oldest first
        self._cache: dict[tuple[int, ...], np.ndarray] = {}     # decoded units, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        m = self._m
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        picks: list[np.ndarray] = []                # per stored axis, the stored indices read
        kept: list[str] = []                        # the stored axes that stay in the result
        for a, n in zip(self._stored_axes, m.shape):
            chosen = range(n)[self._pins[a] if a in self._pins else region.get(a, slice(None))]
            if isinstance(chosen, range):           # an int out of range raised IndexError, like numpy
                kept.append(a)
                picks.append(np.arange(chosen.start, chosen.stop, chosen.step, dtype=np.int64))
            else:
                picks.append(np.array([chosen], np.int64))
        out = np.full([len(p) for p in picks], m.fill, self.dtype)
        if out.size:
            groups = []                             # per axis: (unit index, positions in out, indices in the unit)
            for p, size in zip(picks, m.unit):
                ks = p // size
                groups.append([(int(k), np.flatnonzero(ks == k), p[ks == k] - k * size) for k in np.unique(ks)])
            for combo in np.ndindex(*[len(g) for g in groups]):
                parts = [g[i] for g, i in zip(groups, combo)]
                unit = self._unit(tuple(k for k, _, _ in parts))
                if unit is not None:
                    out[np.ix_(*[pos for _, pos, _ in parts])] = unit[np.ix_(*[local for _, _, local in parts])]
        out = out.reshape([len(p) for a, p in zip(self._stored_axes, picks) if a in kept])
        return np.ascontiguousarray(out.transpose([kept.index(a) for a in SHOWN_AXES if a in kept]))

    def _unit(self, uidx: tuple[int, ...]) -> np.ndarray | None:
        """The decoded chunk (unsharded) or inner chunk (sharded) at position `uidx` of the grid of such units, or
        None when it was never written."""
        if uidx in self._cache:
            self._cache[uidx] = self._cache.pop(uidx)           # most recently used last
            return self._cache[uidx]
        data, where = self._stored(uidx)
        if data is None:
            return None
        unit = self._m.chain.decode(data, self._m.unit, where)
        self._cache[uidx] = unit
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return unit

    def _stored(self, uidx: tuple[int, ...]) -> tuple[bytes | None, str]:
        """(the encoded bytes of unit `uidx` or None when the zip does not hold it, what to call it in an error)."""
        meta, store = self._m, self._store
        key = meta.key(tuple(k // p for k, p in zip(uidx, meta.per_shard)))
        where = store.url(key)
        if key not in store.members:                            # no member: the chunk (shard) was never written
            return None, where
        if not meta.sharded:
            return store.read_whole(key), where
        fh, length = store.file(key)
        if key in self._indexes:
            self._indexes[key] = self._indexes.pop(key)         # most recently used last
        else:
            self._indexes[key] = _shard_index(fh, length, meta, where)
            while len(self._indexes) > INDEXES:
                del self._indexes[next(iter(self._indexes))]
        inner = tuple(k % p for k, p in zip(uidx, meta.per_shard))
        offset, count = (int(v) for v in self._indexes[key][inner])
        if offset == MISSING and count == MISSING:
            return None, where
        where = f"{where} inner chunk {list(inner)} (bytes {offset}-{offset + count - 1})"
        return _range(fh, offset, count, where), where


def _range(fh: BinaryIO, offset: int, count: int, where: str) -> bytes:
    fh.seek(offset)
    data = fh.read(count)
    if len(data) != count:
        raise ValueError(f"{where}: the member ends after {len(data)} of these {count} bytes")
    return data


def _shard_index(fh: BinaryIO, size: int, meta: _Meta, where: str) -> np.ndarray:
    """The index of the shard open as `fh`: (offset, length) in bytes of each inner chunk, in C order."""
    count = meta.index_bytes
    if size < count:
        raise ValueError(f"{where}: {size} bytes are too few for a shard index of {count}")
    data = _range(fh, size - count if meta.index_at_end else 0, count, f"{where} shard index")
    if meta.index_crc:
        data = _checked(data, f"{where} shard index")
    index = np.frombuffer(data, meta.index_dtype).reshape(*meta.per_shard, 2)
    held = index[(index != MISSING).any(axis=-1)].astype(object)    # Python ints: no overflow in offset + length
    if any(offset + length > size for offset, length in held):
        raise ValueError(f"{where}: its shard index points past its {size} bytes")
    return index


def _ints(listed: object) -> tuple[int, ...]:
    """A shape from metadata; () when it is not a list of whole numbers that are not negative."""
    if not isinstance(listed, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0
                                               for n in listed):
        return ()
    return tuple(listed)


def _fill(value: object, dtype: np.dtype, where: str) -> np.generic:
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
        value = int(value)                                      # 0.0 written for an integer type
    if dtype.kind in "iu" and isinstance(value, int) and not is_bool \
            and np.iinfo(dtype).min <= value <= np.iinfo(dtype).max:
        return dtype.type(value)
    raise ValueError(f"{where}: fill_value {value!r} is not a value of {dtype}")


def _axes(params: dict, meta: _Meta) -> str:
    """The axis letters in stored order: `params.axes`, otherwise the array's `dimension_names`."""
    rank, given = len(meta.shape), params.get("axes")

    def fits(names: object) -> bool:
        return (isinstance(names, (list, str)) and len(names) == rank and len(set(names)) == rank
                and all(n in tuple(STORED_AXES) for n in names) and {"y", "x"} <= set(names))

    if given is not None:
        if not isinstance(given, str) or not fits(given):
            raise ValueError(f"params.axes must name the {rank} axes of {meta.where} in stored order, distinct "
                             f"letters from t, c, z, y, x with y and x among them, got {given!r}. The array has "
                             f"{meta.layout()}")
        return given
    names = [n.strip().lower() if isinstance(n, str) else n for n in meta.names] \
        if isinstance(meta.names, list) else meta.names
    if not fits(names):
        raise ValueError(f"{meta.where} has {meta.layout()}: its dimension_names are not {rank} distinct names "
                         "from t, c, z, y, x with y and x among them. Set params.axes to the stored order of the "
                         f"axes in those letters, one for each of the {rank} dimensions (with a reason in the "
                         "binding)")
    return "".join(names)


def _index(params: dict, key: str, axes: str, meta: _Meta) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    layout = f"stored axes {axes}, {meta.layout()}"
    if key not in axes:
        raise ValueError(f"params.{key} is set but {meta.where} has no {key} axis ({layout})")
    n = meta.shape[axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {meta.where} "
                         f"({layout}), got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one Zarr v3 array, got {len(src.urls)} urls")
    store = _Store(io, src.urls[0])
    meta = _Meta(store.where, store.doc)
    axes = _axes(src.params, meta)
    pins = {a: i for a in "tc" for i in [_index(src.params, a, axes, meta)] if i is not None}
    if "t" in axes and "t" not in pins:
        count = meta.shape[axes.index("t")]
        if count != 1:
            raise ValueError(f"{meta.where} has {count} timepoints (stored axes {axes}, {meta.layout()}); set "
                             f"params.t to the one to read, from 0 to {count - 1} (with a reason in the binding)")
        pins["t"] = 0
    return _ZipZarr3Array(store, meta, axes, pins)
