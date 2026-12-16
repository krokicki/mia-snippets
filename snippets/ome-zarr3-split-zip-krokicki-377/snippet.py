"""One resolution level of an OME-Zarr 0.5 image (NGFF multiscales on Zarr v3) whose store is packed in a split zip.

A split (spanned) zip is one archive cut into parts, as `zip -s` writes it: `<name>.z01`, `<name>.z02`, … and, last,
`<name>.zip`, which ends with the central directory. The url is that last part. The directory gives each member
the part it starts in and its offset there; a member's bytes run on from the end of one part into the next. This
snippet reads the directory by range, then of each member only what it needs, from the part (or the two) that
hold it: the image group's `zarr.json`, the level's `zarr.json`, and under the region asked for either whole chunk
members or, of a shard (`sharding_indexed`), its index and inner chunks. No part is fetched whole.

The array is presented with its axes in the order c, z, y, x whatever order the store keeps them in (an image
stored x, y, z is read as zyx), so that it pairs with labels kept the usual way.
"""
import json
import re
import struct
import zlib
from typing import BinaryIO, Callable, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr3-split-zip-krokicki-377"
STORED_AXES = "tczyx"                            # the axis names an OME-Zarr image may have
PRESENTED = "czyx"                               # the order the opened array has its axes in
CACHE_BYTES = 256 << 20                          # decoded (inner) chunks kept per array (most recently used)
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}                     # NGFF (UDUNITS-2) names of the length units read
DTYPES = ("bool", "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32",
          "float64")                             # the Zarr v3 data types read; each is numpy's name for itself
MISSING = 2 ** 64 - 1                            # offset and length of an inner chunk a shard does not hold

EOCD = struct.Struct("<4s4H2LH")                 # end of central directory record
LOCATOR = struct.Struct("<4sLQL")                # zip64 end of central directory locator
EOCD64 = struct.Struct("<4sQ2H2L4Q")             # zip64 end of central directory record, its fixed part
ENTRY = struct.Struct("<4s6H3L5H2L")             # central directory file header, its fixed part
LOCAL = struct.Struct("<4s5H3L2H")               # local file header, its fixed part
TAIL = EOCD.size + 0xFFFF + LOCATOR.size         # the last bytes of the last part that can hold the two records
DIRECTORY_MAX = 256 << 20                        # bytes of central directory read; a longer one is refused
WHOLE_MAX = 4 << 30                              # bytes of one member read whole (a metadata document, a chunk)
SHOWN = 40                                       # names listed in an error


class _Member(NamedTuple):
    """One entry of the central directory."""
    disk: int           # the part its local header is in, from 0
    offset: int         # of its local header in that part
    stored: int         # bytes it takes in the archive
    size: int           # bytes it holds once inflated (= stored for a stored member)
    method: int         # 0 stored, 8 deflated
    flags: int
    crc: int


class _SplitZip:
    """The central directory of a zip of one or more parts, and byte ranges of its members."""

    def __init__(self, io: IO, urls: tuple[str, ...]):
        last = [u for u in urls if u.lower().endswith(".zip")]
        if len(last) != 1:
            raise ValueError(f"{NAME} reads one split zip, given by its last part <name>.zip (the part with the "
                             f"central directory; the others, <name>.z01 …, may be listed with it), got {list(urls)}")
        self.url = last[0]
        self._io = io
        self._files: dict[int, tuple[BinaryIO, int]] = {}       # part -> (open file, its size)
        self._data: dict[str, tuple[int, int]] = {}             # member -> (part, offset) of its first data byte
        self.last, self.parts = 0, [self.url]                   # the last part's number: known after the tail
        fh, size = self._part(0)
        tail_at = max(0, size - TAIL)
        fh.seek(tail_at)
        tail = fh.read(size - tail_at)
        at = tail.rfind(b"PK\x05\x06")
        while at >= 0 and (at + EOCD.size > len(tail)
                           or at + EOCD.size + EOCD.unpack_from(tail, at)[7] != len(tail)):
            at = tail.rfind(b"PK\x05\x06", 0, at)
        if at < 0:
            raise ValueError(f"{self.url}: no end of central directory record in its last {len(tail)} bytes. It "
                             "is not a zip, or not the part that ends a split one: bind the last part, <name>.zip "
                             "of an archive split as <name>.z01, <name>.z02, …")
        _, disk, cd_disk, _, total, cd_size, cd_offset, _ = EOCD.unpack_from(tail, at)
        locator = None
        if at >= LOCATOR.size and tail[at - LOCATOR.size:at - LOCATOR.size + 4] == b"PK\x06\x07":
            _, disk64, offset64, disks = LOCATOR.unpack_from(tail, at - LOCATOR.size)
            disk, locator = max(disks, 1) - 1, (disk64, offset64)
        if disk < 0 or disk > 0xFFFF:
            raise ValueError(f"{self.url}: its end of central directory record numbers it part {disk + 1}")
        # the tail was read as part 0 before the number of parts was known: it is the last part
        self.last, self._files = disk, {disk: self._files[0]}
        stem, ext = self.url[:-len(".zip")], self.url[-len(".zip"):]
        z = "Z" if ext == ".ZIP" else "z"                       # as the last part writes its own extension
        self.parts = [f"{stem}.{z}{k + 1:02d}" for k in range(disk)] + [self.url]
        other = sorted(set(urls) - set(self.parts))
        if other:
            raise ValueError(f"{self.url} is the last of {disk + 1} parts, which are {self.parts}; the urls also "
                             f"name {other}")
        if locator is not None:
            record = self._span(locator[0], locator[1], EOCD64.size, "its zip64 end of central directory record")
            sig, _, _, _, _, cd_disk, _, total, cd_size, cd_offset = EOCD64.unpack(record)
            if sig != b"PK\x06\x06":
                raise ValueError(f"{self.url}: no zip64 end of central directory record at byte {locator[1]} of "
                                 f"part {locator[0] + 1}, where its locator points")
        if cd_size > DIRECTORY_MAX:
            raise ValueError(f"{self.url}: a central directory of {cd_size} bytes is not read (over "
                             f"{DIRECTORY_MAX})")
        directory = self._span(cd_disk, cd_offset, cd_size, "its central directory")
        self.members = _entries(directory, total, self.url)

    def _part(self, disk: int) -> tuple[BinaryIO, int]:
        """Part `disk` open for range reads, and its size."""
        if disk not in self._files:
            url = self.parts[disk] if self.last else self.url
            try:
                try:
                    fh = self._io.open(url)
                except NeedsFetch:      # no Content-Length, or a server without Range: the part whole, if the
                    fh = self._io.fetch(url).open("rb")     # job's byte cap takes it
            except Exception as e:      # io raises its HTTP client's status error
                if getattr(getattr(e, "response", None), "status_code", None) == 404:
                    raise FileNotFoundError(
                        f"{url} not found (HTTP 404): it is part {disk + 1} of the {self.last + 1} that the "
                        f"directory in {self.url} counts, named as zip -s names the parts of a split archive "
                        f"({self.parts})") from e
                raise
            self._files[disk] = (fh, fh.seek(0, 2))
        return self._files[disk]

    def _span(self, disk: int, offset: int, count: int, what: str) -> bytes:
        """`count` bytes of the archive from byte `offset` of part `disk`, running on into the parts after it."""
        pieces = []
        while count:
            if disk > self.last:
                raise ValueError(f"{self.url}: {what} runs past the end of the last part")
            fh, size = self._part(disk)
            if offset < size:
                take = min(count, size - offset)
                fh.seek(offset)
                piece = fh.read(take)
                if len(piece) != take:
                    raise ValueError(f"{self.parts[disk]}: {len(piece)} bytes read of {take} at byte {offset}")
                pieces.append(piece)
                count -= take
                offset += take
            disk, offset = disk + 1, offset - size
        return b"".join(pieces)

    def _start(self, name: str) -> tuple[int, int]:
        """(part, offset) of the first data byte of `name`: past its local header, whose name must be this one."""
        if name not in self._data:
            m = self.members[name]
            if m.flags & 1:
                raise ValueError(f"{self.url}::{name} is encrypted")
            raw = name.encode("utf-8" if m.flags & 0x800 else "cp437")
            head = self._span(m.disk, m.offset, LOCAL.size + len(raw), f"the local header of {name!r}")
            sig, _, _, _, _, _, _, _, _, name_len, extra_len = LOCAL.unpack_from(head)
            if sig != b"PK\x03\x04" or head[LOCAL.size:] != raw or name_len != len(raw):
                raise ValueError(f"{self.parts[m.disk]}: no local file header of {name!r} at byte {m.offset}, "
                                 f"where the directory in {self.url} has this member (found {head[:4]!r}): the "
                                 "parts are not those of one archive")
            self._data[name] = (m.disk, m.offset + LOCAL.size + name_len + extra_len)
        return self._data[name]

    def read(self, name: str, start: int, count: int) -> bytes:
        """Bytes [start, start + count) of the stored member `name`, from the part or parts they lie in."""
        m = self.members[name]
        if m.method != 0:
            raise ValueError(f"{self.url}::{name} is compressed in the zip (method {m.method}), so no byte range "
                             "of it can be read: this snippet reads the inner chunks of a shard that the zip stores")
        if start < 0 or start + count > m.stored:
            raise ValueError(f"{self.url}::{name}: bytes {start}-{start + count - 1} lie outside its {m.stored}")
        disk, offset = self._start(name)
        return self._span(disk, offset + start, count, f"member {name!r}")

    def whole(self, name: str) -> bytes:
        """The member `name` whole, stored or deflated, checked against the directory's size and CRC-32."""
        m = self.members[name]
        if m.method not in (0, 8):
            raise ValueError(f"{self.url}::{name}: zip compression method {m.method} is not stored (0) or "
                             "deflated (8)")
        if max(m.stored, m.size) > WHOLE_MAX:
            raise ValueError(f"{self.url}::{name}: a member of {max(m.stored, m.size)} bytes is not read whole")
        disk, offset = self._start(name)
        data = self._span(disk, offset, m.stored, f"member {name!r}")
        if m.method == 8:
            data = zlib.decompress(data, -15)
        if len(data) != m.size or zlib.crc32(data) != m.crc:
            raise ValueError(f"{self.url}::{name}: the bytes read do not have the size and CRC-32 its directory "
                             f"entry states ({len(data)} bytes for {m.size})")
        return data


def _entries(directory: bytes, total: int, url: str) -> dict[str, _Member]:
    """The members a central directory lists, by name; directories (names ending in /) are left out."""
    members, at = {}, 0
    for _ in range(total):
        if at + ENTRY.size > len(directory) or directory[at:at + 4] != b"PK\x01\x02":
            raise ValueError(f"{url}: its central directory is cut short or damaged at entry {len(members) + 1} "
                             f"of {total}")
        (_, _, _, flags, method, _, _, crc, stored, size, name_len, extra_len, comment_len, disk, _, _,
         offset) = ENTRY.unpack_from(directory, at)
        at += ENTRY.size
        name = directory[at:at + name_len].decode("utf-8" if flags & 0x800 else "cp437")
        extra = directory[at + name_len:at + name_len + extra_len]
        at += name_len + extra_len + comment_len
        field = 0
        while field + 4 <= len(extra):          # zip64: 8-byte values of the fields that are all ones, in order
            tag, length = struct.unpack_from("<2H", extra, field)
            if tag == 1:
                body = extra[field + 4:field + 4 + length]
                wide = [8 if v == 0xFFFFFFFF else 0 for v in (size, stored, offset)] + [4 if disk == 0xFFFF else 0]
                if sum(wide) > len(body):
                    raise ValueError(f"{url}: the zip64 field of {name!r} is too short")
                values, pos = [], 0
                for width, value in zip(wide, (size, stored, offset, disk)):
                    values.append(int.from_bytes(body[pos:pos + width], "little") if width else value)
                    pos += width
                size, stored, offset, disk = values
            field += 4 + length
        if not name.endswith("/"):
            members[name] = _Member(disk, offset, stored, size, method, flags, crc)
    return members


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


class _Level:
    """`zarr.json` of one level array: its shape, dtype, chunk grid, chunk keys and codecs."""

    def __init__(self, archive: _SplitZip, path: str):
        self.path, self.url = path, f"{archive.url}::{path}"
        url = self.url
        meta = _json(archive, f"{path}/zarr.json")
        if meta is None:
            raise FileNotFoundError(f"{url}/zarr.json is not a member of the zip: the multiscales name this level, "
                                    "but it is no Zarr v3 array")
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            raise ValueError(f"{url}/zarr.json: zarr_format {meta.get('zarr_format')!r}, node_type "
                             f"{meta.get('node_type')!r}; a level must be a Zarr v3 array")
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
            raise ValueError(f"{url}: shape {self.shape} with chunk_shape {self.chunks}")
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
        names = meta.get("dimension_names")
        self.names: list[str] | None = [n.lower() for n in names] \
            if isinstance(names, list) and all(isinstance(n, str) for n in names) else None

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
        """The zip member that is the chunk (or shard) at grid position `cidx`."""
        return f"{self.path}/" + self._separator.join(self._prefix + [str(k) for k in cidx])


class _OmeZarrArray:
    def __init__(self, archive: _SplitZip, level: _Level, axes: str, voxel_nm: dict[str, float] | None,
                 pins: dict[str, int]):
        self._zip, self._l, self._stored_axes = archive, level, axes
        self._pins = pins                           # stored axis -> its one index
        self.axes = "".join(a for a in PRESENTED if a in axes and a not in pins)
        size, unit = dict(zip(axes, level.shape)), dict(zip(axes, level.unit))
        self.shape: tuple[int, ...] = tuple(size[a] for a in self.axes)
        self.dtype = level.dtype
        self.access = "plane" if all(unit[a] >= size[a] for a in "yx") else "chunk"
        voxel = {a: voxel_nm[a] for a in self.axes if a in "zyx"} if voxel_nm else None
        self.voxel_size_nm: dict[str, float] | None = voxel or None
        self._indexes: dict[tuple[int, ...], np.ndarray | None] = {}    # shard -> its index, None: no such member
        self._absent: set[tuple[int, ...]] = set()                      # units that were never written
        self._cache: dict[tuple[int, ...], np.ndarray] = {}             # decoded units, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sels = [self._pins[a] if a in self._pins else region.get(a, slice(None)) for a in self._stored_axes]
        block = self._select(sels)
        kept = [a for a, s in zip(self._stored_axes, sels) if isinstance(s, slice)]     # the block's axes, as stored
        return np.ascontiguousarray(block.transpose([kept.index(a) for a in PRESENTED if a in kept]))

    def _select(self, sels: list[int | slice]) -> np.ndarray:
        """numpy-style selection of the stored array, one int or slice per stored axis; an int drops its axis."""
        picks = [range(n)[s] if isinstance(s, slice) else range(range(n)[s], range(n)[s] + 1)
                 for s, n in zip(sels, self._l.shape)]  # an int out of range raises IndexError, like numpy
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
        unit_shape = self._l.unit
        out = np.full([h - l for l, h in zip(lo, hi)], self._l.fill, self.dtype)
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
        unit = self._l.chain.decode(data, self._l.unit, where)
        self._cache[uidx] = unit
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values()) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return unit

    def _stored(self, uidx: tuple[int, ...]) -> tuple[bytes | None, str]:
        """(the encoded bytes of unit `uidx` or None when the zip does not hold it, what to call it in an error)."""
        level, archive = self._l, self._zip
        if not level.sharded:
            key = level.key(uidx)
            where = f"{archive.url}::{key}"
            return (archive.whole(key) if key in archive.members else None), where
        shard = tuple(k // p for k, p in zip(uidx, level.per_shard))
        inner = tuple(k % p for k, p in zip(uidx, level.per_shard))
        key = level.key(shard)
        where = f"{archive.url}::{key}"
        if shard not in self._indexes:
            self._indexes[shard] = _shard_index(archive, key, level, where) if key in archive.members else None
        index = self._indexes[shard]
        if index is None:                                   # no shard member: none of its inner chunks was written
            return None, where
        offset, count = (int(v) for v in index[inner])
        if offset == MISSING and count == MISSING:
            return None, where
        return archive.read(key, offset, count), f"{where} inner chunk {list(inner)} (bytes {offset}-" \
                                                 f"{offset + count - 1})"


def _shard_index(archive: _SplitZip, key: str, level: _Level, where: str) -> np.ndarray:
    """The index of the shard that is member `key`: (offset, length) in bytes of each inner chunk, in C order."""
    size, count = archive.members[key].stored, level.index_bytes
    if size < count:
        raise ValueError(f"{where}: {size} bytes are too few for a shard index of {count}")
    data = archive.read(key, size - count if level.index_at_end else 0, count)
    if level.index_crc:
        data = _checked(data, f"{where} shard index")
    index = np.frombuffer(data, level.index_dtype).reshape(*level.per_shard, 2)
    held = index[(index != MISSING).any(axis=-1)].astype(object)    # Python ints: no overflow in offset + length
    if any(offset + length > size for offset, length in held):
        raise ValueError(f"{where}: its shard index points past its {size} bytes")
    return index


def _json(archive: _SplitZip, name: str) -> dict | None:
    """The JSON object that is member `name`, or None when the zip has no such member."""
    if name not in archive.members:
        return None
    doc = json.loads(archive.whole(name))
    if not isinstance(doc, dict):
        raise ValueError(f"{archive.url}::{name} is not a JSON object")
    return doc


def _ints(listed: object) -> tuple[int, ...]:
    """A shape from metadata; () when it is not a list of whole numbers."""
    if not isinstance(listed, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in listed):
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


def _groups(archive: _SplitZip) -> str:
    """The directories of the zip that hold a `zarr.json`, for an error: what `params.group` may name."""
    found = sorted(n[:-len("zarr.json")].rstrip("/") for n in archive.members
                   if n == "zarr.json" or n.endswith("/zarr.json"))
    if not found:
        v2 = any(n.rpartition("/")[2] in (".zgroup", ".zattrs", ".zarray") for n in archive.members)
        return (f"none of its {len(archive.members)} members is a zarr.json"
                + (": it holds a Zarr v2 store (.zgroup, .zattrs, .zarray), which this snippet does not read"
                   if v2 else ""))
    shown = ", ".join("'' (the zip's root)" if d == "" else repr(d) for d in found[:SHOWN])
    return (f"its directories with a zarr.json are {shown}"
            + (f" and {len(found) - SHOWN} more" if len(found) > SHOWN else ""))


def _image(archive: _SplitZip, group: str) -> dict:
    """`attributes.ome` of the image group that is directory `group` of the zip ('' for its root)."""
    name = f"{group}/zarr.json" if group else "zarr.json"
    where = f"{archive.url}::{name}"
    meta = _json(archive, name)
    if meta is None:
        raise FileNotFoundError(f"{where} is not a member of the zip: params.group must be the directory of the "
                                f"zip that is the image group of an OME-Zarr 0.5 image ('' or unset for the zip's "
                                f"root). {archive.url}: {_groups(archive)}")
    if meta.get("zarr_format") != 3:
        raise ValueError(f"{where}: zarr_format {meta.get('zarr_format')!r}, this snippet reads Zarr v3")
    if meta.get("node_type") == "array":
        raise ValueError(f"{where} is a Zarr v3 array, not an image group: set params.group to the group that "
                         f"names it as a level ({group.rpartition('/')[0]!r} when it is the directory above) and "
                         f"choose the level with params.level. {archive.url}: {_groups(archive)}")
    attrs = meta.get("attributes") if isinstance(meta.get("attributes"), dict) else {}
    ome = attrs.get("ome")
    if not isinstance(ome, dict) or not isinstance(ome.get("multiscales"), list) or not ome["multiscales"]:
        found = sorted(ome) if isinstance(ome, dict) else sorted(attrs)
        raise ValueError(f"{where} has no attributes.ome.multiscales (found "
                         f"{'attributes.ome' if isinstance(ome, dict) else 'attributes'} keys {found}): "
                         "params.group must be one OME-Zarr 0.5 image, not a plate, a well, a labels group or a "
                         f"bioformats2raw series collection. {archive.url}: {_groups(archive)}")
    return ome


def _axes(listed: object, rank: int, where: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes`."""
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name")).lower() if isinstance(a, dict) else "" for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{where} multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


def _voxel_nm(axes: str, units: list[str | None], transforms: list[object]) -> dict[str, float] | None:
    """The level's `scale` (times the multiscale's own, when it has one) in nm for each spatial axis; None when a
    scale is missing or not positive, or a spatial axis has no length unit this snippet knows."""
    scale, found = [1.0] * len(axes), False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                s = tr.get("scale")
                if (not isinstance(s, list) or len(s) != len(axes)
                        or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in s)):
                    return None
                scale, found = [a * float(b) for a, b in zip(scale, s)], True
    voxel = {a: s * NM_PER_UNIT.get(str(u), 0.0) for a, s, u in zip(axes, scale, units) if a in "zyx"}
    return voxel if found and all(v > 0 for v in voxel.values()) else None


def _channels(ome: dict, count: int) -> list[str]:
    """What the image calls each of its `count` channels (`omero.channels[].label`), '' where it does not say."""
    omero = ome.get("omero") if isinstance(ome.get("omero"), dict) else {}
    listed = omero.get("channels") if isinstance(omero.get("channels"), list) else []
    labels = [str(ch.get("label") or "") if isinstance(ch, dict) else "" for ch in listed]
    return labels if len(labels) == count else [""] * count


def _index(params: dict, key: str, axes: str, level: _Level, offers: Callable[[int], str]) -> int | None:
    """params[key] as an index on the stored axis `key`, checked against its length; None when not given."""
    value = params.get(key)
    if value is None:
        return None
    if key not in axes:
        raise ValueError(f"params.{key} is set but {level.url} has no {key} axis (axes {axes} {level.shape})")
    n = level.shape[axes.index(key)]
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < n:
        raise ValueError(f"params.{key} must be an index from 0 to {n - 1} on the {key} axis of {level.url} "
                         f"({axes} {level.shape}), got {value!r}{offers(n)}")
    return value


def open_array(src: Source, io: IO) -> Array:
    archive = _SplitZip(io, tuple(src.urls))
    group = src.params.get("group", "")
    if not isinstance(group, str):
        raise ValueError(f"params.group must be a directory of the zip, got {group!r}. {archive.url}: "
                         f"{_groups(archive)}")
    group = re.sub(r"(^|/)zarr\.json$", "", group.strip("/")).strip("/")
    ome = _image(archive, group)
    where = f"{archive.url}::{group + '/' if group else ''}zarr.json"
    ms = ome["multiscales"][0]
    datasets = [d for d in ms.get("datasets") or [] if isinstance(d, dict) and isinstance(d.get("path"), str)] \
        if isinstance(ms, dict) else []
    if not datasets:
        raise ValueError(f"{where}: its first multiscale lists no datasets")
    number = src.params.get("level", 0)
    if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < len(datasets):
        offers = "; ".join(f"{i}: path {d['path']!r}, coordinateTransformations "
                           f"{json.dumps(d.get('coordinateTransformations'))}" for i, d in enumerate(datasets))
        raise ValueError(f"params.level must be an index from 0 to {len(datasets) - 1} into the levels of "
                         f"{where}, got {number!r}. The levels are {offers}")
    dataset = datasets[number]
    level = _Level(archive, "/".join(p for p in (group, dataset["path"].strip("/")) if p))
    axes, units = _axes(ms.get("axes"), len(level.shape), where)
    if level.names is not None and level.names != list(axes) and sorted(level.names) == sorted(axes):
        raise ValueError(f"{level.url}/zarr.json dimension_names {level.names} contradict the order of the "
                         f"multiscales axes {list(axes)} of {where}")
    voxel_nm = _voxel_nm(axes, units, [dataset.get("coordinateTransformations"),
                                       ms.get("coordinateTransformations")])

    def channel_names(count: int) -> str:
        labels = _channels(ome, count)
        if not any(labels):
            return f". {where} names no channels (omero.channels)"
        return ". The channels are " + ", ".join(f"{i}: {label!r}" for i, label in enumerate(labels))

    pins = {a: i for a, offers in (("t", lambda n: ""), ("c", channel_names))
            for i in [_index(src.params, a, axes, level, offers)] if i is not None}
    if "t" in axes and "t" not in pins:
        if level.shape[axes.index("t")] != 1:
            raise ValueError(f"{level.url} has {level.shape[axes.index('t')]} timepoints ({axes} {level.shape}); "
                             "set params.t to the one to read, from 0 (with a reason in the binding)")
        pins["t"] = 0
    return _OmeZarrArray(archive, level, axes, voxel_nm, pins)
