"""One level array of an OME-Zarr 0.5 image (Zarr v3) whose store is a zip (`.ozx`), at one timepoint.

The url is `<zip url>::<array dir>` or `<zip url>::<array dir>/zarr.json`, e.g.
`…/SEC61B_DENV.ozx::0/0/fov0000/0/zarr.json`. The array's chunks are zip members `<array dir>/c/<i>/<j>/…`, each
either one chunk or one shard (`sharding_indexed`): a shard's index says where each inner chunk lies in the
member, and a read asks for those bytes only. Inside a blosc inner chunk only the blosc blocks that hold the
region are fetched and decoded. The image group one directory up names the axes, the voxel size
(`attributes.ome.multiscales`) and the channels (`attributes.ome.omero.channels`). An `Array` has no time axis:
`params.t` fixes it, and `params.c` picks channels by index or by name.
"""
import json
import struct
import zlib
from typing import BinaryIO, Callable

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ome-zarr3-zip-i330"
STORED_AXES = "tczyx"                            # letters an axis name may map to; t is taken by params.t
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) this snippet converts
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
DTYPES: dict[str, str] = {                       # Zarr v3 data_type -> numpy type code, without byte order
    "bool": "b1", "int8": "i1", "int16": "i2", "int32": "i4", "int64": "i8", "uint8": "u1", "uint16": "u2",
    "uint32": "u4", "uint64": "u8", "float16": "f2", "float32": "f4", "float64": "f8",
}
WHOLE: dict[str, Callable[[bytes], bytes]] = {   # compressors of a chunk; all but blosc are decoded whole
    "blosc": lambda b: bytes(imagecodecs.blosc_decode(b)),
    "zstd": lambda b: bytes(imagecodecs.zstd_decode(b)),
    "gzip": lambda b: zlib.decompress(b, 31),
}
FLOATS = {"NaN": float("nan"), "Infinity": float("inf"), "-Infinity": float("-inf")}
MISSING = 2**64 - 1                              # offset and length of an inner chunk the shard does not hold
RAW_BLOCK = 1 << 16                              # bytes an uncompressed chunk is read in
CACHE_BYTES = 128 << 20                          # chunks decoded whole that are kept per array (most recently used)
FILES = 8                                        # chunk members kept open per array
LISTED = 200                                     # array names an error lists at most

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


class _Meta:
    """`zarr.json` of one array inside a zip, which of its chunk members exist, and what the image group above it
    says: axes, voxel size and channel names."""

    def __init__(self, io: IO, url: str):
        zip_url, _, member = url.rstrip("/").partition("::")
        member = member.strip("/")
        if member == "zarr.json" or member.endswith("/zarr.json"):
            member = member[:-len("zarr.json")].rstrip("/")
        self.zip_url, self.url = zip_url, f"{zip_url}::{member}"
        self.under = f"{self.url}/" if member else f"{zip_url}::"     # what the array's member names follow
        prefix = f"{member}/" if member else ""
        names = set(io.list(zip_url))
        nodes = {n[:-len("zarr.json")].rstrip("/") for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
        parents = {n[:i] for n in nodes for i, ch in enumerate(n) if ch == "/"} | ({""} if nodes - {""} else set())
        arrays = sorted(nodes - parents)             # the nodes with no node below them
        offered = (", ".join(arrays[:LISTED]) + (f", … ({len(arrays)} in all)" if len(arrays) > LISTED else "")
                   if arrays else "none (no <dir>/zarr.json member: not a Zarr v3 store"
                   + (", but it has .zarray members: Zarr v2" if any(n.endswith(".zarray") for n in names) else "")
                   + ")")
        if member not in nodes:
            raise FileNotFoundError(
                f"{url}: the url must be <zip url>::<array dir> (or its zarr.json member) of one Zarr v3 array, one "
                f"per binding entry; {prefix}zarr.json is not a member. "
                f"Arrays in this zip: {offered}")
        meta = _json(io, f"{self.under}zarr.json")
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            below = [a for a in arrays if a.startswith(prefix)]
            raise ValueError(f"{self.under}zarr.json is a {meta.get('node_type')!r} of zarr_format "
                             f"{meta.get('zarr_format')!r}, not a Zarr v3 array. Arrays below it: "
                             f"{', '.join(below[:LISTED]) or 'none'}")
        self.shape = tuple(int(n) for n in meta["shape"])
        rank = len(self.shape)
        grid = meta.get("chunk_grid") or {}
        if grid.get("name") != "regular":
            raise ValueError(f"{self.url}: chunk_grid {grid.get('name')!r}, only 'regular' is read")
        self.chunks = _shape(grid["configuration"]["chunk_shape"], rank, f"{self.url}: chunk_shape")
        if str(meta.get("data_type")) not in DTYPES:
            raise ValueError(f"{self.url}: data_type {meta.get('data_type')!r} is not one of {sorted(DTYPES)}")
        if meta.get("storage_transformers"):
            raise ValueError(f"{self.url}: storage_transformers {meta['storage_transformers']!r} are not read")
        codecs = _codecs(meta.get("codecs"), f"{self.url}: codecs")
        self.sharded = [c[0] for c in codecs] == ["sharding_indexed"]
        self.inner = self.chunks                    # the unit that is compressed: an inner chunk, or the chunk
        self.index_big, self.index_crc, self.index_at_end = False, False, True
        if self.sharded:
            conf = codecs[0][1]
            self.inner = _shape(conf.get("chunk_shape"), rank, f"{self.url}: sharding chunk_shape")
            if any(c % i for c, i in zip(self.chunks, self.inner)):
                raise ValueError(f"{self.url}: inner chunks {self.inner} do not divide the shard {self.chunks}")
            index = _codecs(conf.get("index_codecs"), f"{self.url}: index_codecs")
            if [c[0] for c in index] not in (["bytes"], ["bytes", "crc32c"]):
                raise ValueError(f"{self.url}: index_codecs {[c[0] for c in index]} are not bytes or bytes, crc32c")
            self.index_big = index[0][1].get("endian") == "big"
            self.index_crc = len(index) == 2
            if conf.get("index_location", "end") not in ("start", "end"):
                raise ValueError(f"{self.url}: index_location {conf.get('index_location')!r}")
            self.index_at_end = conf.get("index_location", "end") == "end"
            codecs = _codecs(conf.get("codecs"), f"{self.url}: sharding codecs")
        self.per = tuple(c // i for c, i in zip(self.chunks, self.inner))    # inner chunks per shard, per axis
        listed = [c[0] for c in codecs]
        if (not listed or listed[0] != "bytes" or listed[1:] not in
                [tail for z in ([], *([n] for n in WHOLE)) for tail in (z, z + ["crc32c"])]):
            raise ValueError(f"{self.url}: codecs {listed} are not bytes, then at most one of {sorted(WHOLE)}, then "
                             "at most crc32c" + (" (inside sharding_indexed)" if self.sharded else ""))
        order = {"little": "<", "big": ">"}.get(str(codecs[0][1].get("endian", "little")))
        if order is None:
            raise ValueError(f"{self.url}: bytes codec endian {codecs[0][1].get('endian')!r}")
        self.stored = np.dtype(DTYPES[str(meta["data_type"])]).newbyteorder(order)   # as in the chunks
        self.compressor: str | None = listed[1] if len(listed) > 1 and listed[1] != "crc32c" else None
        self.checksum = listed[-1] == "crc32c"      # 4 bytes after each encoded chunk; not checked
        fill = meta.get("fill_value")
        if isinstance(fill, str) and fill not in FLOATS or self.stored.kind != "f" and isinstance(fill, str):
            raise ValueError(f"{self.url}: fill_value {fill!r} is not read")
        native = self.stored.newbyteorder("=")
        self.fill = np.array(0 if fill is None else FLOATS.get(fill, fill) if isinstance(fill, str) else fill
                             ).astype(native)[()]
        encoding = meta.get("chunk_key_encoding") or {}
        style, conf = encoding.get("name", "default"), encoding.get("configuration") or {}
        if style not in ("default", "v2"):
            raise ValueError(f"{self.url}: chunk_key_encoding {style!r}")
        self.separator: str = conf.get("separator") or ("/" if style == "default" else ".")
        self.prefix = f"c{self.separator}" if style == "default" else ""
        self.members = {n[len(prefix):] for n in names if n.startswith(prefix)}

        group = member.rpartition("/")[0]
        doc = f"{group}/zarr.json" if group else "zarr.json"
        attrs = (_json(io, f"{zip_url}::{doc}").get("attributes") or {}) if member and doc in names else {}
        ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
        where = f"{zip_url}::{doc}"
        found = _multiscale(ome, member.rpartition("/")[2])
        self.voxel_nm: dict[str, float] | None = None
        if found is not None:
            image, dataset = found
            axes = image.get("axes") if isinstance(image.get("axes"), list) else []
            names_ = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in axes]
            units = [a.get("unit") if isinstance(a, dict) else None for a in axes]
            source = f"{where} multiscales axes"
        else:                                       # no image group lists this array: its own dimension_names
            names_ = [str(n).lower() for n in meta.get("dimension_names") or []]
            units = [None] * len(names_)
            source = f"{self.under}zarr.json dimension_names (no multiscales of {where} lists dataset " \
                     f"{member.rpartition('/')[2]!r})"
        if (len(names_) != rank or any(n not in tuple(STORED_AXES) for n in names_) or len(set(names_)) != rank
                or not {"y", "x"} <= set(names_)):
            raise ValueError(f"{source} {names_} are not {rank} distinct axes named t, c, z, y, x with y and x "
                             f"among them, one per dimension of the array {self.shape}")
        self.axes = "".join(names_)
        if found is not None:
            self.voxel_nm = _voxel_nm(self.axes, units, [found[1].get("coordinateTransformations"),
                                                         found[0].get("coordinateTransformations")])
        self.labels: list[str] | None = None        # channel names, when the group names one per channel
        omero = ome.get("omero")
        channels = omero.get("channels") if isinstance(omero, dict) else None
        if "c" in self.axes and isinstance(channels, list) and len(channels) == self.shape[self.axes.index("c")]:
            self.labels = [str(ch.get("label")) if isinstance(ch, dict) else str(ch) for ch in channels]

    def offered(self) -> str:
        """The channels of the array as a param error lists them."""
        n = self.shape[self.axes.index("c")]
        return ", ".join(f"{i}: {self.labels[i]}" if self.labels else str(i) for i in range(n))


class _ZipZarr3:
    """The stored array with its time axis fixed at one index and its channel axis cut to the chosen channels."""

    def __init__(self, io: IO, meta: _Meta, t: int | None, c: object):
        self._io, self._m = io, meta
        self._t: int | None = None
        if "t" in meta.axes:
            n = meta.shape[meta.axes.index("t")]
            if t is None and n != 1:
                raise ValueError(f"{meta.url} has {n} timepoints ({meta.axes} {meta.shape}); set params.t to one of "
                                 f"0..{n - 1} (one timepoint per binding entry)")
            if t is not None and not 0 <= t < n:
                raise ValueError(f"params.t {t} is outside the {n} timepoints of {meta.url} ({meta.axes} "
                                 f"{meta.shape}): 0..{n - 1}")
            self._t = t or 0
        elif t is not None:
            raise ValueError(f"params.t {t} given, but {meta.url} has no time axis ({meta.axes} {meta.shape})")
        self._channels: list[int] | None = None     # stored indices of the channels presented, in their order
        if "c" in meta.axes:
            self._channels = _channels(meta, c)
        elif c is not None:
            raise ValueError(f"params.c {c!r} given, but {meta.url} has no channel axis ({meta.axes} {meta.shape})")
        one = self._channels is not None and len(self._channels) == 1    # one channel: no c axis is presented
        self.axes = "".join(a for a in meta.axes if a != "t" and not (a == "c" and one))
        self.shape: tuple[int, ...] = tuple(len(self._channels) if a == "c" else meta.shape[meta.axes.index(a)]
                                            for a in self.axes)
        self.dtype = meta.stored.newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = meta.voxel_nm
        self.access = "chunk"
        self.channels: list[str] | None = None if self._channels is None or meta.labels is None else \
            [meta.labels[i] for i in self._channels]
        self._files: dict[str, tuple[BinaryIO, int]] = {}       # chunk member -> (file, length), oldest first
        self._indexes: dict[str, np.ndarray] = {}               # shard member -> its index, (inner chunks, 2)
        self._frames: dict[tuple[str, int], tuple] = {}         # (member, offset) -> how that inner chunk is laid out
        self._whole: dict[tuple[str, int], np.ndarray] = {}     # inner chunks decoded whole, oldest first

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        m = self._m
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region keys {unknown} are not axes of this array ({self.axes})")
        picks: list[np.ndarray] = []                # per stored axis, the stored indices read
        kept: list[bool] = []                       # whether the axis is in the result
        for a, n in zip(m.axes, m.shape):
            if a == "t":
                index: np.ndarray = np.array(self._t)
            elif a == "c":
                index = np.asarray(self._channels)[region.get("c", slice(None)) if "c" in self.axes else 0]
            else:
                index = np.arange(n)[region.get(a, slice(None))]   # an int out of range raises IndexError
            kept.append(index.ndim == 1)
            picks.append(index.reshape(-1))
        out = np.full([len(p) for p in picks], m.fill, self.dtype)
        if out.size:
            groups = []                             # per axis: (inner chunk index, positions in out, indices in it)
            for p, size in zip(picks, m.inner):
                ks = p // size
                groups.append([(int(k), np.flatnonzero(ks == k), p[ks == k] - k * size) for k in np.unique(ks)])
            for combo in np.ndindex(*[len(g) for g in groups]):
                parts = [g[i] for g, i in zip(groups, combo)]
                block = self._inner([k for k, _, _ in parts], [local for _, _, local in parts])
                if block is not None:
                    out[np.ix_(*[pos for _, pos, _ in parts])] = block
        return out.reshape([len(p) for p, keep in zip(picks, kept) if keep])

    def _inner(self, k: list[int], local: list[np.ndarray]) -> np.ndarray | None:
        """The elements `local` (indices per axis) of inner chunk `k`, or None when it was never written."""
        m = self._m
        key = m.prefix + m.separator.join(str(i // n) for i, n in zip(k, m.per))
        if key not in m.members:
            return None                             # the zip has no member for this chunk (shard)
        fh, length = self._file(key)
        offset, nbytes = 0, length
        if m.sharded:
            if key not in self._indexes:
                self._indexes[key] = self._index(key, fh, length)
            offset, nbytes = (int(v) for v in self._indexes[key][np.ravel_multi_index([i % n for i, n in zip(k, m.per)],
                                                                                       m.per)])
            if offset == MISSING and nbytes == MISSING:
                return None
        where = f"{m.under}{key}" + (f" inner chunk {[i % n for i, n in zip(k, m.per)]}" if m.sharded else "")
        size = int(np.prod(m.inner)) * m.stored.itemsize
        mode, base, block, starts, head = self._frame(key, fh, offset, nbytes, size, where)
        blocks = np.zeros(0, np.int64)
        if mode != "whole":
            blocks = _blocks(m.inner, local, m.stored.itemsize, block, size)
        if mode == "whole" or (key, offset) in self._whole or 2 * len(blocks) > -(-size // block):
            return self._decoded(key, fh, offset, nbytes, size, where)[np.ix_(*local)]
        buffer = np.empty(size, np.uint8)           # only the blocks read are ever written to it
        for run in np.split(blocks, np.flatnonzero(np.diff(blocks) != 1) + 1):
            first, last = int(run[0]), int(run[-1])
            if mode == "raw":
                lo, hi = first * block, min(size, (last + 1) * block)
                buffer[lo:hi] = np.frombuffer(_exactly(fh, base + lo, hi - lo, where), np.uint8)
                continue
            data = _exactly(fh, base + int(starts[first]), int(starts[last + 1] - starts[first]), where)
            for b in range(first, last + 1):
                lo, hi = b * block, min(size, (b + 1) * block)
                part = data[starts[b] - starts[first]:starts[b + 1] - starts[first]]
                # one blosc block as a frame of its own: the header's sizes are this block's, and a last, shorter
                # block is marked "not split" (0x10), as blosc never splits it into one stream per byte
                frame = struct.pack("<4B4I", head[0], head[1], head[2] | (0x10 if hi - lo < block else 0), head[3],
                                    hi - lo, hi - lo, 20 + len(part), 20) + part
                plain = imagecodecs.blosc_decode(frame)
                if len(plain) != hi - lo:
                    raise ValueError(f"{where}: blosc block {b} decoded to {len(plain)} bytes, not {hi - lo}")
                buffer[lo:hi] = np.frombuffer(plain, np.uint8)
        return buffer.view(m.stored).reshape(m.inner)[np.ix_(*local)]

    def _file(self, key: str) -> tuple[BinaryIO, int]:
        """The chunk member, open for range reads (staged whole when the zip deflates it), and its length."""
        if key in self._files:
            self._files[key] = self._files.pop(key)     # most recently used last
            return self._files[key]
        url = f"{self._m.under}{key}"
        try:
            fh = self._io.open(url)
        except NeedsFetch:
            fh = open(self._io.fetch(url), "rb")
        self._files[key] = fh, fh.seek(0, 2)
        while len(self._files) > FILES:
            self._files.pop(next(iter(self._files)))[0].close()
        return self._files[key]

    def _index(self, key: str, fh: BinaryIO, length: int) -> np.ndarray:
        """A shard's index: (offset, length) in the member of each inner chunk, in C order."""
        m = self._m
        count = int(np.prod(m.per))
        nbytes = 16 * count + 4 * m.index_crc
        where = f"{m.under}{key}"
        if length < nbytes:
            raise ValueError(f"{where}: {length} bytes cannot hold the shard index of {count} inner chunks ({nbytes})")
        data = _exactly(fh, length - nbytes if m.index_at_end else 0, nbytes, where)
        if m.index_crc and _crc32c(data[:-4]) != struct.unpack("<I", data[-4:])[0]:
            raise ValueError(f"{where}: the shard index does not match its crc32c checksum")
        index = np.frombuffer(data[:16 * count], ">u8" if m.index_big else "<u8").reshape(count, 2).astype(np.uint64)
        held = index[(index != MISSING).any(axis=1)]
        if len(held) and int((held[:, 0] + held[:, 1]).max()) > length:
            raise ValueError(f"{where}: the shard index points past the member's {length} bytes")
        return index

    def _frame(self, key: str, fh: BinaryIO, offset: int, nbytes: int, size: int, where: str) -> tuple:
        """How the encoded chunk at `offset` of the member can be read in part: (mode, where its bytes or blosc
        frame start, block size in decoded bytes, blosc block starts with the frame's end appended, blosc header).
        `raw`: the decoded bytes lie there; `blosc`: blocks of a blosc frame; `whole`: only decoded whole."""
        m = self._m
        if (key, offset) in self._frames:
            return self._frames[key, offset]
        frame: tuple = ("whole", offset, size, None, None)
        if m.compressor is None:
            if nbytes != size + 4 * m.checksum:
                raise ValueError(f"{where}: {nbytes} bytes, an uncompressed {m.stored} chunk of {m.inner} holds "
                                 f"{size + 4 * m.checksum}")
            frame = ("raw", offset, RAW_BLOCK, None, None)
        elif m.compressor == "blosc" and nbytes >= 16:
            head = struct.unpack("<4B3I", _exactly(fh, offset, 16, where))
            version, _, flags, _, plain, block, packed = head
            if plain != size:
                raise ValueError(f"{where}: the blosc frame holds {plain} bytes, a {m.stored} chunk of {m.inner} "
                                 f"holds {size}")
            count = -(-size // block) if block > 0 else 0
            if version == 2 and flags & 0x02 and packed == 16 + size <= nbytes:
                frame = ("raw", offset + 16, RAW_BLOCK, None, None)     # blosc stored the bytes as they are
            elif version == 2 and not flags & 0x02 and count and 16 + 4 * count <= packed <= nbytes:
                starts = np.frombuffer(_exactly(fh, offset + 16, 4 * count, where), "<i4").astype(np.int64)
                starts = np.append(starts, packed)
                if starts[0] == 16 + 4 * count and (np.diff(starts) > 0).all():   # blocks in order, end to end
                    frame = ("blosc", offset, block, starts, head)
        self._frames[key, offset] = frame
        while len(self._frames) > 64:
            del self._frames[next(iter(self._frames))]
        return frame

    def _decoded(self, key: str, fh: BinaryIO, offset: int, nbytes: int, size: int, where: str) -> np.ndarray:
        """One inner chunk decoded whole; up to CACHE_BYTES of them are kept, and always the last."""
        m = self._m
        if (key, offset) in self._whole:
            self._whole[key, offset] = self._whole.pop((key, offset))    # most recently used last
            return self._whole[key, offset]
        data = _exactly(fh, offset, nbytes, where)
        if m.checksum:
            data = data[:-4]
        if m.compressor is not None:
            data = WHOLE[m.compressor](data)
        if len(data) != size:
            raise ValueError(f"{where}: {len(data)} bytes decoded, a {m.stored} chunk of {m.inner} holds {size}")
        chunk = np.frombuffer(data, m.stored).reshape(m.inner)
        self._whole[key, offset] = chunk
        while len(self._whole) > 1 and sum(c.nbytes for c in self._whole.values()) > CACHE_BYTES:
            del self._whole[next(iter(self._whole))]
        return chunk


def _blocks(shape: tuple[int, ...], local: list[np.ndarray], itemsize: int, block: int, size: int) -> np.ndarray:
    """The blocks (of `block` decoded bytes each) of a C-order chunk of `shape` that hold the elements `local`
    (indices per axis): for every row along the last axis, the blocks from its first to its last element asked."""
    rows = np.zeros(1, np.int64)                    # offset, in elements, of each row asked for
    for i, n in zip(local[:-1], shape[:-1]):
        rows = np.add.outer(rows * n, i).reshape(-1)
    rows *= shape[-1]
    first = (rows + int(local[-1].min())) * itemsize // block
    last = ((rows + int(local[-1].max()) + 1) * itemsize - 1) // block
    edges = np.zeros(-(-size // block) + 1, np.int64)
    np.add.at(edges, first, 1)
    np.add.at(edges, last + 1, -1)
    return np.flatnonzero(np.cumsum(edges[:-1]) > 0)


def _exactly(fh: BinaryIO, offset: int, count: int, where: str) -> bytes:
    fh.seek(offset)
    data = fh.read(count)
    if len(data) != count:
        raise ValueError(f"{where}: {len(data)} of the {count} bytes at {offset} could be read")
    return data


def _json(io: IO, url: str) -> dict:
    """A JSON member: by range when the zip stores it, staged when it is deflated."""
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:
        data = io.fetch(url).read_bytes()
    doc = json.loads(data)
    if not isinstance(doc, dict):
        raise ValueError(f"{url} is not a JSON object")
    return doc


def _shape(listed: object, rank: int, what: str) -> tuple[int, ...]:
    if (not isinstance(listed, list) or len(listed) != rank
            or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in listed)):
        raise ValueError(f"{what} {listed!r} is not {rank} positive integers")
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


def _channels(meta: _Meta, c: object) -> list[int]:
    """Stored channel indices for `params.c`: an index, a channel name, or a list of them; all when it is not set."""
    n = meta.shape[meta.axes.index("c")]
    if c is None:
        return list(range(n))
    chosen: list[int] = []
    for item in c if isinstance(c, list) else [c]:
        if isinstance(item, int) and not isinstance(item, bool) and 0 <= item < n:
            index = item
        elif isinstance(item, str) and meta.labels is not None and meta.labels.count(item) == 1:
            index = meta.labels.index(item)
        else:
            raise ValueError(f"params.c {item!r} is not a channel of {meta.url}: give an index or a name from "
                             f"{meta.offered()} (or a list of them)")
        chosen.append(index)
    if not chosen or len(set(chosen)) != len(chosen):
        raise ValueError(f"params.c {c!r} must name at least one channel and none twice; {meta.url} has "
                         f"{meta.offered()}")
    return chosen


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one array, got {len(src.urls)} urls")
    t = src.params.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be an integer index on the time axis, got {t!r}")
    return _ZipZarr3(io, _Meta(io, src.urls[0]), t, src.params.get("c"))
