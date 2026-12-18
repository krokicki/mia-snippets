"""One level array of an OME-Zarr 0.5 image (Zarr v3) whose store is the members of a gzip-compressed tar archive.

The url is the `.zarr.tar.gz` itself and `params.array` names the array's directory in it, e.g.
`Femur_01_80kV_ome.zarr/HR/0`: the directory whose `zarr.json` says `node_type: array`. Its chunks are the members
`<array>/c/<z>/<y>/<x>`, each one chunk or one shard (`sharding_indexed`).

A tar.gz has no index and cannot be read by range, and the `zarr.json` members lie anywhere in it (in the archives
this was written for, each behind the chunks of its array). Opening an array therefore needs every byte of the
archive: the first array opened on it stages it whole with `io.fetch` (once: the dataset cache keeps it) and
inflates it once from its first byte to its end. The pass keeps no pixel: only where each member lies in the
inflated stream, the `zarr.json` members, and a copy of the inflater's state every 1 to 16 MiB of compressed bytes
(at most MARKS of them). A chunk is then read by resuming the kept state before it and inflating to the next one,
so a read costs the chunks its region touches and no second pass. The index is kept for the process: every array
bound to the archive shares the one pass.

The group one directory up names the axes and the voxel size (`attributes.ome.multiscales`).
"""
import bisect
import json
import posixpath
import struct
import tarfile
import zlib
from typing import Any, BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "ome-zarr3-targz-array-i687"
GZIP = b"\x1f\x8b"
STEP = 1 << 20              # compressed bytes inflated at a time
MARKS = 4096                # inflater states kept at most (about 42 KB each), a whole number of STEPs apart
SEGMENT_BYTES = 64 << 20    # inflated stretches between two kept states that are held (most recently used)
MAX_META = 4 << 20          # a zarr.json, a pax header or a long name larger than this is not kept
MAX_CHUNK = 2 << 30         # a larger encoded chunk is not one this snippet should hold in memory
CACHE_BYTES = 256 << 20     # decoded chunks kept per array (most recently used)
LISTED = 200                # arrays an error lists at most
STORED_AXES = "tczyx"       # letters an axis name may map to; a t axis must have one entry
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) this snippet converts
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
DTYPES: dict[str, str] = {                       # Zarr v3 data_type -> numpy type code, without byte order
    "bool": "b1", "int8": "i1", "int16": "i2", "int32": "i4", "int64": "i8", "uint8": "u1", "uint16": "u2",
    "uint32": "u4", "uint64": "u8", "float16": "f2", "float32": "f4", "float64": "f8",
}
WHOLE: dict[str, Callable[[bytes], bytes]] = {   # compressors of a chunk
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "gzip": lambda b: zlib.decompress(b, 47),
}
FLOATS = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}
MISSING = 2**64 - 1         # offset and length of an inner chunk the shard does not hold
REGULAR = (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.CONTTYPE)
NAMED_BY = (tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE, tarfile.SOLARIS_XHDTYPE)     # carry the next member's name
SKIPPED = (tarfile.GNUTYPE_LONGLINK, tarfile.XGLTYPE)
Inflate = Any               # zlib's decompression object, whose type has no public name

_CRC_TABLE: list[int] = []
for _i in range(256):
    for _ in range(8):
        _i = (_i >> 1) ^ (0x82F63B78 if _i & 1 else 0)
    _CRC_TABLE.append(_i)


def _crc32c(data: bytes) -> int:
    """CRC-32C (Castagnoli) of `data`, as the `crc32c` codec appends it (little endian) to a shard index."""
    crc = 0xFFFFFFFF
    for b in data:
        crc = _CRC_TABLE[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _name(name: str) -> str:
    """A member name as it is compared: `./a.zarr/HR/0/` and `a.zarr/HR/0` are one."""
    return posixpath.normpath(name)


class _Inflater:
    """The inflated stream of a gzip file (of several gzip members, if it is that) from a compressed offset on."""

    def __init__(self, fh: BinaryIO, where: str, at: int = 0, state: Inflate = None):
        self._fh, self._where = fh, where
        self.at = at                    # compressed bytes consumed
        self.state: Inflate = state if state is not None else zlib.decompressobj(31)
        self._started = state is not None       # self.state has been fed something
        self._members = 0               # gzip members that ended in this run
        self.ended = False              # the file's last gzip member has ended

    def step(self, n: int) -> bytes | None:
        """What the next n compressed bytes inflate to, all of them consumed; None at the end of the file."""
        if self.ended:
            return None
        self._fh.seek(self.at)
        data = self._fh.read(n)
        last = len(data) < n            # the file ends with these bytes
        self.at += len(data)
        if not data and self._started:
            raise ValueError(f"{self._where}: the gzip stream is cut off after {self.at} bytes")
        out = []
        while data:
            if self._members and not self._started and not data.strip(b"\0"):
                data = b""              # padding behind the last gzip member
                break
            try:
                out.append(self.state.decompress(data))
            except zlib.error as e:
                raise ValueError(f"{self._where}: not a gzip stream near byte {self.at - len(data)}: {e}") from None
            self._started = True
            if not self.state.eof:
                break
            data, self.state = self.state.unused_data, zlib.decompressobj(31)   # the next gzip member, if any
            self._members, self._started = self._members + 1, False
        if not data and not self._started and last:
            self.ended = True           # the file's bytes are used up at the end of a gzip member
            return b"".join(out) if out else None
        return b"".join(out)


class _Archive:
    """Where every regular member of a tar.gz lies in its inflated stream, from one pass over it."""

    def __init__(self, io: IO, url: str):
        self.io, self.url = io, url
        self._fh: BinaryIO = open(io.fetch(url), "rb")      # every byte of it is needed: see the module's docstring
        start = self._fh.read(8)
        if start[:2] != GZIP:
            raise ValueError(f"{url} is not a gzip file (it starts {start!r}): {NAME} reads a Zarr v3 store that is "
                             "the members of a .tar.gz; a plain tar, a zip or a directory needs another snippet")
        self.members: dict[str, tuple[int, int]] = {}   # name -> (offset of its data in the inflated stream, size)
        self.meta: dict[str, bytes] = {}                # the zarr.json members, by name
        self.v2 = False                                 # a .zarray member was seen: a Zarr v2 store
        self._marks: list[tuple[int, int, Inflate]] = []    # (inflated offset, compressed offset, inflater state)
        self._every = max(1, -(-self._fh.seek(0, 2) // (MARKS * STEP))) * STEP      # compressed bytes between two
        self._segments: dict[int, bytes] = {}           # mark number -> the inflated bytes up to the next mark
        self._nodes: dict[str, dict] | None = None
        self._scan()

    def _scan(self) -> None:
        run = _Inflater(self._fh, self.url)
        at = 0                              # inflated offset of the next byte the inflater gives
        carry = b""                         # the inflated bytes before `at` that the next item starts in
        want, take = 0, tarfile.BLOCKSIZE   # the next item to look at: its inflated offset and length
        item: tuple[str, str, int] | None = None    # None: a tar header; else (kind, name, offset behind the member)
        override: dict[str, str] = {}       # what a long-name or pax member said about the member after it
        end = 0                             # where the data of the last member ends
        marked = -self._every               # compressed offset of the last kept state
        while True:
            if run.at - marked >= self._every:
                self._marks.append((at, run.at, run.state.copy()))
                marked = run.at
            out = run.step(STEP)
            if out is None:
                break
            data, lo = (carry + out, at - len(carry)) if carry else (out, at)
            at += len(out)
            while want + take <= at:
                block = data[want - lo:want - lo + take]
                if item is not None:
                    kind, name, after = item
                    if kind == "meta":
                        self.meta[name] = block
                    elif kind == "pax":
                        override.update(_pax(block))
                    else:
                        override["path"] = block.rstrip(b"\0").decode("utf-8", "surrogateescape")
                    want, take, item = after, tarfile.BLOCKSIZE, None
                    continue
                if not block.strip(b"\0"):
                    want += tarfile.BLOCKSIZE       # the end-of-archive blocks and their padding
                    continue
                try:
                    info = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
                except tarfile.TarError as e:
                    raise ValueError(f"{self.url}: the gzip file does not hold a tar archive (inflated byte {want}: "
                                     f"{e}); {NAME} reads a .tar.gz") from None
                name, size = "", info.size
                if info.type not in NAMED_BY + SKIPPED:
                    name, size = _name(override.get("path", info.name)), int(override.get("size", size))
                    override = {}
                body = want + tarfile.BLOCKSIZE
                after = body + -(-size // tarfile.BLOCKSIZE) * tarfile.BLOCKSIZE
                end = body + size
                if info.type in NAMED_BY:
                    if size > MAX_META:
                        raise ValueError(f"{self.url}: a tar name header of {size} bytes at inflated byte {want}")
                    kind = "name" if info.type == tarfile.GNUTYPE_LONGNAME else "pax"
                    want, take, item = body, size, (kind, name, after)
                elif info.type in REGULAR:
                    self.members[name] = (body, size)
                    self.v2 = self.v2 or posixpath.basename(name) == ".zarray"
                    if posixpath.basename(name) == "zarr.json" and size <= MAX_META:
                        want, take, item = body, size, ("meta", name, after)
                    else:
                        want = after
                else:
                    want = after        # directories and links; a GNU long link name; a pax global header
            carry = data[want - lo:] if want < at else b""
        if end > at:
            raise ValueError(f"{self.url}: the archive ends at inflated byte {at}, inside a member that ends at {end}")
        if not self.members:
            raise ValueError(f"{self.url}: a gzip file that holds no tar member")

    def read(self, name: str, offset: int = 0, size: int | None = None) -> bytes:
        """`size` bytes at `offset` of one member (all of it by default), from the stretches of the inflated stream
        between two kept states that hold them."""
        start, length = self.members[name]
        size = length - offset if size is None else size
        if offset < 0 or size < 0 or offset + size > length:
            raise ValueError(f"{self.url}: bytes {offset}..{offset + size} are outside member {name!r} ({length} bytes)")
        if size > MAX_CHUNK:
            raise ValueError(f"{self.url}: {size} bytes of member {name!r} are more than the {MAX_CHUNK} this snippet "
                             "holds in memory")
        start += offset
        mark = bisect.bisect_right(self._marks, start, key=lambda m: m[0]) - 1
        parts, have = [], 0
        while have < size:
            if mark >= len(self._marks):
                raise ValueError(f"{self.url}: member {name!r} is cut off")
            at = self._marks[mark][0]
            parts.append(self._segment(mark)[max(0, start - at):start + size - at])
            have += len(parts[-1])
            mark += 1
        return b"".join(parts)

    def _segment(self, mark: int) -> bytes:
        """The inflated bytes from kept state `mark` to the next one. Up to SEGMENT_BYTES are held, so the members
        that lie together in the archive (the chunks of one directory) are inflated once."""
        if mark in self._segments:
            self._segments[mark] = self._segments.pop(mark)     # most recently used last
            return self._segments[mark]
        _, compressed, state = self._marks[mark]
        run = _Inflater(self._fh, self.url, compressed, state.copy())
        parts = []
        for _ in range(self._every // STEP):
            out = run.step(STEP)
            if out is None:
                break
            parts.append(out)
        self._segments[mark] = data = b"".join(parts)
        while len(self._segments) > 1 and sum(len(s) for s in self._segments.values()) > SEGMENT_BYTES:
            del self._segments[next(iter(self._segments))]
        return data

    def nodes(self) -> dict[str, dict]:
        """The Zarr v3 nodes of the archive: the `zarr.json` document of each directory that has one."""
        if self._nodes is None:
            self._nodes = {}
            for name, body in self.meta.items():
                try:
                    doc = json.loads(body)
                except ValueError:
                    continue            # not a node; an array asked for there is answered with the list of arrays
                if isinstance(doc, dict):
                    self._nodes[posixpath.dirname(name) or "."] = doc
        return self._nodes

    def offered(self) -> str:
        """The arrays of the archive, as an error lists them."""
        arrays = sorted((path, doc) for path, doc in self.nodes().items() if doc.get("node_type") == "array")
        if not arrays:
            return ("none (no <dir>/zarr.json member says node_type array: not a Zarr v3 store"
                    + (", but it has .zarray members: Zarr v2" if self.v2 else "") + ")")
        return "; ".join(f"{path!r} (shape {doc.get('shape')}, {doc.get('data_type')})" for path, doc in
                         arrays[:LISTED]) + (f"; … ({len(arrays)} in all)" if len(arrays) > LISTED else "")


def _pax(block: bytes) -> dict[str, str]:
    """The `path` and `size` records of a pax extended header (`<length> <key>=<value>\\n`, one after another)."""
    found, at = {}, 0
    while at < len(block) and block[at:at + 1].isdigit():
        length = int(block[at:block.index(b" ", at)])
        key, _, value = block[block.index(b" ", at) + 1:at + length - 1].partition(b"=")
        if key in (b"path", b"size"):
            found[key.decode()] = value.decode("utf-8", "surrogateescape")
        at += length
    return found


_ARCHIVES: dict[str, _Archive] = {}     # by url: the arrays of one binding share one pass


def _archive(io: IO, url: str) -> _Archive:
    known = _ARCHIVES.get(url)
    if known is None or known.io is not io:
        known = _ARCHIVES[url] = _Archive(io, url)
    return known


class _TarZarr3:
    """One Zarr v3 array of the archive, with a time axis of one entry left out."""

    def __init__(self, archive: _Archive, array: str | None):
        self._archive = archive
        nodes = archive.nodes()
        arrays = [path for path, doc in nodes.items() if doc.get("node_type") == "array"]
        if array is None:
            if len(arrays) != 1:
                raise ValueError(f"{archive.url} holds {len(arrays)} Zarr v3 arrays; set params.array to one of: "
                                 f"{archive.offered()}")
            array = arrays[0]
        path = _name(array)
        if posixpath.basename(path) == "zarr.json":
            path = posixpath.dirname(path) or "."
        if path not in arrays:
            what = f"is a Zarr v3 {nodes[path].get('node_type')!r}, not an array" if path in nodes else \
                "is not a directory with a zarr.json member"
            raise ValueError(f"params.array {array!r} {what} in {archive.url}; set it to one level array, one per "
                             f"binding entry. Arrays in this archive: {archive.offered()}")
        self._path = path
        self._where = where = f"{archive.url} array {path}"
        meta = nodes[path]
        if meta.get("zarr_format") != 3:
            raise ValueError(f"{where}: zarr_format {meta.get('zarr_format')!r}, not 3")
        self._shape = _shape(meta.get("shape"), None, f"{where}: shape")
        rank = len(self._shape)
        grid = meta.get("chunk_grid") if isinstance(meta.get("chunk_grid"), dict) else {}
        if grid.get("name") != "regular":
            raise ValueError(f"{where}: chunk_grid {grid.get('name')!r}, only 'regular' is read")
        self._chunks = _shape((grid.get("configuration") or {}).get("chunk_shape"), rank, f"{where}: chunk_shape")
        if str(meta.get("data_type")) not in DTYPES:
            raise ValueError(f"{where}: data_type {meta.get('data_type')!r} is not one of {sorted(DTYPES)}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{where}: storage_transformers {meta['storage_transformers']!r} are not read")
        codecs = _codecs(meta.get("codecs"), f"{where}: codecs")
        self._sharded = [c[0] for c in codecs] == ["sharding_indexed"]
        self._inner = self._chunks                  # the unit that is compressed: an inner chunk, or the chunk
        self._index_big, self._index_crc, self._index_at_end = False, False, True
        if self._sharded:
            conf = codecs[0][1]
            self._inner = _shape(conf.get("chunk_shape"), rank, f"{where}: sharding chunk_shape")
            if any(c % i for c, i in zip(self._chunks, self._inner)):
                raise ValueError(f"{where}: inner chunks {self._inner} do not divide the shard {self._chunks}")
            index = _codecs(conf.get("index_codecs"), f"{where}: index_codecs")
            if [c[0] for c in index] not in (["bytes"], ["bytes", "crc32c"]):
                raise ValueError(f"{where}: index_codecs {[c[0] for c in index]} are not bytes or bytes, crc32c")
            self._index_big = index[0][1].get("endian") == "big"
            self._index_crc = len(index) == 2
            if conf.get("index_location", "end") not in ("start", "end"):
                raise ValueError(f"{where}: index_location {conf.get('index_location')!r}")
            self._index_at_end = conf.get("index_location", "end") == "end"
            codecs = _codecs(conf.get("codecs"), f"{where}: sharding codecs")
        self._per = tuple(c // i for c, i in zip(self._chunks, self._inner))    # inner chunks per shard, per axis
        listed = [c[0] for c in codecs]
        if (not listed or listed[0] != "bytes" or listed[1:] not in
                [tail for z in ([], *([n] for n in WHOLE)) for tail in (z, z + ["crc32c"])]):
            raise ValueError(f"{where}: codecs {listed} are not bytes, then at most one of {sorted(WHOLE)}, then "
                             "at most crc32c" + (" (inside sharding_indexed)" if self._sharded else ""))
        order = {"little": "<", "big": ">"}.get(str(codecs[0][1].get("endian", "little")))
        if order is None:
            raise ValueError(f"{where}: bytes codec endian {codecs[0][1].get('endian')!r}")
        self._stored = np.dtype(DTYPES[str(meta["data_type"])]).newbyteorder(order)     # as in the chunks
        self._compressor: str | None = listed[1] if len(listed) > 1 and listed[1] != "crc32c" else None
        self._checksum = listed[-1] == "crc32c"     # 4 bytes after each encoded chunk; not checked
        self.dtype = self._stored.newbyteorder("=")
        fill = meta.get("fill_value")
        if isinstance(fill, str) and (fill not in FLOATS or self._stored.kind != "f") \
                or not isinstance(fill, (str, int, float, type(None))):
            raise ValueError(f"{where}: fill_value {fill!r} is not read")
        self._fill = np.array(0 if fill is None else FLOATS.get(fill, fill) if isinstance(fill, str) else fill
                              ).astype(self.dtype)[()]
        encoding = meta.get("chunk_key_encoding") if isinstance(meta.get("chunk_key_encoding"), dict) else {}
        style, conf = encoding.get("name", "default"), encoding.get("configuration") or {}
        if style not in ("default", "v2") or conf.get("separator", "/") not in ("/", "."):
            raise ValueError(f"{where}: chunk_key_encoding {encoding!r}")
        self._separator: str = conf.get("separator") or ("/" if style == "default" else ".")
        self._prefix = f"c{self._separator}" if style == "default" else ""

        # axes and voxel size: the multiscale of the group one directory up that lists this array
        group = posixpath.dirname(path) or "."
        attrs = nodes[group].get("attributes") if path != "." and group in nodes else None
        attrs = attrs if isinstance(attrs, dict) else {}
        ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs     # 0.5, or the unprefixed 0.4 keys
        found = _multiscale(ome, posixpath.basename(path))
        if found is not None:
            listed_axes = found[0].get("axes") if isinstance(found[0].get("axes"), list) else []
            names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in listed_axes]
            units = [a.get("unit") if isinstance(a, dict) else None for a in listed_axes]
            source = f"{archive.url} group {group}: multiscales axes"
        else:                                       # no group lists this array: its own dimension_names
            names = [str(n).lower() for n in meta.get("dimension_names") or []]
            units = [None] * len(names)
            source = f"{where}: dimension_names (no multiscales of the group above lists it)"
        if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
                or not {"y", "x"} <= set(names)):
            raise ValueError(f"{source} {names} are not {rank} distinct axes named t, c, z, y, x with y and x among "
                             f"them, one per dimension of the array {self._shape}")
        self._axes = "".join(names)
        if "t" in names and self._shape[names.index("t")] != 1:
            raise ValueError(f"{where} has {self._shape[names.index('t')]} timepoints ({self._axes} {self._shape}); "
                             f"{NAME} presents no time axis and reads only an array whose t has one entry")
        self.axes = self._axes.replace("t", "")
        self.shape: tuple[int, ...] = tuple(n for a, n in zip(self._axes, self._shape) if a != "t")
        self.voxel_size_nm: dict[str, float] | None = None
        if found is not None:
            self.voxel_size_nm = _voxel_nm(self._axes, units, [found[1].get("coordinateTransformations"),
                                                               found[0].get("coordinateTransformations")])
        self.access = "chunk"
        self._indexes: dict[str, np.ndarray] = {}                       # shard member -> its index
        self._cache: dict[tuple[int, ...], np.ndarray | None] = {}      # decoded inner chunks, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        picks: list[np.ndarray] = []                # per stored axis, the stored indices read
        kept: list[bool] = []                       # whether the axis is in the result
        for a, n in zip(self._axes, self._shape):
            index = np.array(0) if a == "t" else np.arange(n)[region.get(a, slice(None))]   # int out of range raises
            kept.append(index.ndim == 1)
            picks.append(index.reshape(-1))
        out = np.full([len(p) for p in picks], self._fill, self.dtype)
        if out.size:
            groups = []                             # per axis: (inner chunk index, positions in out, indices in it)
            for p, size in zip(picks, self._inner):
                ks = p // size
                groups.append([(int(k), np.flatnonzero(ks == k), p[ks == k] - k * size) for k in np.unique(ks)])
            for combo in np.ndindex(*[len(g) for g in groups]):
                parts = [g[i] for g, i in zip(groups, combo)]
                block = self._chunk(tuple(k for k, _, _ in parts))
                if block is not None:
                    out[np.ix_(*[pos for _, pos, _ in parts])] = block[np.ix_(*[local for _, _, local in parts])]
        return out.reshape([len(p) for p, keep in zip(picks, kept) if keep])

    def _chunk(self, k: tuple[int, ...]) -> np.ndarray | None:
        """Inner chunk `k` decoded, or None when it was never written. Up to CACHE_BYTES are kept."""
        if k in self._cache:
            self._cache[k] = self._cache.pop(k)     # most recently used last
            return self._cache[k]
        self._cache[k] = chunk = self._decode(k)
        while len(self._cache) > 1 and sum(c.nbytes for c in self._cache.values() if c is not None) > CACHE_BYTES:
            del self._cache[next(iter(self._cache))]
        return chunk

    def _decode(self, k: tuple[int, ...]) -> np.ndarray | None:
        archive = self._archive
        key = self._prefix + self._separator.join(str(i // n) for i, n in zip(k, self._per))
        name = _name(posixpath.join(self._path, key))
        if name not in archive.members:
            return None                             # the archive has no member for this chunk (shard)
        offset, nbytes = 0, archive.members[name][1]
        where = f"{archive.url} member {name}"
        if self._sharded:
            if name not in self._indexes:
                self._indexes[name] = self._index(name, nbytes, where)
            inside = [i % n for i, n in zip(k, self._per)]
            offset, nbytes = (int(v) for v in self._indexes[name][np.ravel_multi_index(inside, self._per)])
            if offset == MISSING and nbytes == MISSING:
                return None
            where += f" inner chunk {inside}"
        data = archive.read(name, offset, nbytes)
        if self._checksum:
            data = data[:-4]
        if self._compressor is not None:
            try:
                data = WHOLE[self._compressor](data)
            except Exception as e:
                raise ValueError(f"{where}: {len(data)} bytes are not a {self._compressor} chunk: {e}") from None
        size = int(np.prod(self._inner)) * self._stored.itemsize
        if len(data) != size:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {self._stored} chunk of {self._inner} holds {size}")
        return np.frombuffer(data, self._stored).reshape(self._inner)

    def _index(self, name: str, length: int, where: str) -> np.ndarray:
        """A shard's index: (offset, length) in the member of each inner chunk, in C order."""
        count = int(np.prod(self._per))
        nbytes = 16 * count + 4 * self._index_crc
        if length < nbytes:
            raise ValueError(f"{where}: {length} bytes cannot hold the shard index of {count} inner chunks ({nbytes})")
        data = self._archive.read(name, length - nbytes if self._index_at_end else 0, nbytes)
        if self._index_crc and _crc32c(data[:-4]) != struct.unpack("<I", data[-4:])[0]:
            raise ValueError(f"{where}: the shard index does not match its crc32c checksum")
        index = np.frombuffer(data[:16 * count], ">u8" if self._index_big else "<u8").reshape(count, 2).astype(np.uint64)
        held = index[(index != MISSING).any(axis=1)]
        if len(held) and int((held[:, 0] + held[:, 1]).max()) > length:
            raise ValueError(f"{where}: the shard index points past the member's {length} bytes")
        return index


def _shape(listed: object, rank: int | None, what: str) -> tuple[int, ...]:
    if (not isinstance(listed, list) or rank is not None and len(listed) != rank
            or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in listed)):
        raise ValueError(f"{what} {listed!r} is not {'' if rank is None else f'{rank} '}positive integers")
    return tuple(listed)


def _codecs(listed: object, what: str) -> list[tuple[str, dict]]:
    """(name, configuration) of each codec; a codec may be written as its bare name."""
    if not isinstance(listed, list) or not all(isinstance(c, (dict, str)) for c in listed):
        raise ValueError(f"{what} {listed!r} is not a list of codecs")
    return [(c, {}) if isinstance(c, str) else (str(c.get("name")), c.get("configuration") or {}) for c in listed]


def _multiscale(ome: dict, path: str) -> tuple[dict, dict] | None:
    """(multiscale, dataset) of the entry of the group's `multiscales` whose `datasets` list the directory `path`."""
    multiscales = ome.get("multiscales")
    for ms in multiscales if isinstance(multiscales, list) else []:
        for ds in ms.get("datasets") or [] if isinstance(ms, dict) else []:
            if isinstance(ds, dict) and str(ds.get("path")).strip("/") == path:
                return ms, ds
    return None


def _voxel_nm(axes: str, units: list[object], transforms: list[object]) -> dict[str, float] | None:
    """The dataset's `scale` (times the multiscale's own, when it has one) in nm for each spatial axis; None when
    there is no scale, one is malformed or not positive, or a spatial axis has no length unit this snippet knows.
    `translation` is not read."""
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
    return voxel if found and voxel and all(v > 0 for v in voxel.values()) else None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array of one archive, got {len(src.urls)} urls")
    array = src.params.get("array")
    if array is not None and not isinstance(array, str):
        raise ValueError(f"params.array must be the array's directory in the archive, got {array!r}")
    return _TarZarr3(_archive(io, src.urls[0]), array)
