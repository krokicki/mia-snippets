"""Grey TIFF stacks that are members of a 7z archive published in several volumes (.7z.001, .7z.002, ...) or in
one file, chosen by a glob over the member names and presented as one array: every plane of every member, member
after member in name order, as z.

Nothing is fetched whole. The volumes are read as one byte stream by range, and the 7z header at its end is
parsed here over the standard library's `lzma`. A member lies somewhere in its folder's unpacked stream, and an
LZMA2 stream can be unpacked from any chunk that starts with an empty dictionary (7-Zip starts one every few
dictionary sizes). Where those chunks lie in the packed bytes the archive does not say, so `_Store._locate`
looks for one near a member: it guesses a packed position, finds the chunk boundaries there (`_Store._resets`),
unpacks from the first chunk with an empty dictionary and tells where in the folder it is from the CRC32s the
archive records for its members (`_Store._identify`). Every member handed on has the size and the CRC32 the
archive gives for it, however it was reached.
"""
import io as stdio
import lzma
import re
import struct
import threading
import zlib
from bisect import bisect_right, insort
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 22                 # packed bytes are asked for in aligned pieces of this size: one request each
FEED = 1 << 18                  # packed bytes given to a decoder at a time
SPAN = (1 << 16) + 6            # the longest LZMA2 chunk with its header: any such run of bytes holds a chunk start
CHAIN = 24                      # chunk headers that must follow one another before a chunk start is believed
PROBES = 16                     # guesses at a packed position for one member before the nearest known start is used
MATCHED = 16                    # members in a row compared with the archive's CRC32s to tell where a start lies
BIG = 1 << 28                   # a folder with a member larger than this is unpacked from its first byte only
KEPT = 1 << 29                  # bytes of members kept as stored, per archive, the oldest dropped first
LIVE = 4                        # decoders kept where they stopped, per archive (each holds its dictionary)
SIZES = 8                       # distinct member sizes an array may have: one member of each is read at open
SHOWN = 12                      # lines of an error's listing
TIFF = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
Region = dict[str, int | slice]
# property ids of the 7z header (7zFormat.txt)
(END, HEADER, ARCHIVE_PROPERTIES, ADDITIONAL_STREAMS, MAIN_STREAMS, FILES, PACK_INFO, UNPACK_INFO, SUBSTREAMS,
 SIZE, CRC, FOLDER, UNPACK_SIZES, STREAM_COUNTS, EMPTY_STREAM, EMPTY_FILE, ANTI, NAMES) = range(0x12)
ENCODED_HEADER = 0x17
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"      # the codec ids this reader unpacks


class _Parts:
    """The volumes of an archive, in order, as one byte stream read by range."""

    def __init__(self, urls: tuple[str, ...], io: IO):
        self.urls = urls
        self._files: list[BinaryIO] = [io.open(u) for u in urls]
        self._ends: list[int] = []
        for fh in self._files:
            self._ends.append((self._ends[-1] if self._ends else 0) + fh.seek(0, 2))
        self.size = self._ends[-1]
        self._pieces: OrderedDict[int, bytes] = OrderedDict()

    def exact(self, at: int, n: int) -> bytes:
        """Bytes [at, at + n) of the stream, cut at its end; nothing else is asked for."""
        out, end = [], min(at + n, self.size)
        k = bisect_right(self._ends, at)
        while at < end:
            start = self._ends[k - 1] if k else 0
            self._files[k].seek(at - start)
            data = self._files[k].read(min(end, self._ends[k]) - at)
            if not data:
                raise ValueError(f"{self.urls[k]}: no bytes at {at - start} of its {self._ends[k] - start}")
            out.append(data)
            at += len(data)
            k += at >= self._ends[k]
        return b"".join(out)

    def read(self, at: int, n: int) -> bytes:
        """As `exact`, through aligned pieces of PIECE bytes of which the last few are held: what a decoder or a
        walk over chunk headers reads in small steps reaches the host as few requests."""
        out, end = [], min(at + n, self.size)
        while at < end:
            k = at // PIECE
            piece = self._pieces.get(k)
            if piece is None:
                piece = self._pieces[k] = self.exact(k * PIECE, PIECE)
                while len(self._pieces) > 4:
                    self._pieces.popitem(last=False)
            else:
                self._pieces.move_to_end(k)
            out.append(piece[at - k * PIECE:end - k * PIECE])
            at += len(out[-1])
        return b"".join(out)


class _Folder(NamedTuple):
    """One packed stream of the archive and how to unpack it."""
    coders: tuple[tuple[bytes, bytes], ...]     # (codec id, properties) of each coder
    plain: bool         # one coder with one input and one output: the packed stream is its input
    offset: int         # of the packed stream in the archive file
    packed: int         # its length there
    size: int           # of the unpacked stream
    crc: int | None     # CRC32 of the unpacked stream, when the archive gives it


class _Member(NamedTuple):
    name: str
    folder: int         # index of its folder
    offset: int         # of its bytes in the folder's unpacked stream
    size: int
    crc: int | None     # CRC32 of its bytes, when the archive gives it


class _Fields:
    """A 7z header's bytes, read field by field. Running off the end raises."""

    def __init__(self, data: bytes, url: str):
        self._data, self._pos, self._url = data, 0, url

    def take(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._data):
            raise ValueError(f"{self._url}: the 7z header ends inside a field (at byte {self._pos} of "
                             f"{len(self._data)})")
        self._pos += n
        return self._data[self._pos - n:self._pos]

    def byte(self) -> int:
        return self.take(1)[0]

    def rest(self) -> bytes:
        return self.take(len(self._data) - self._pos)

    def number(self) -> int:
        """A 7z variable-length integer: the leading 1 bits of the first byte count the bytes that follow
        (little-endian), and its other bits are the value's high bits."""
        first, value = self.byte(), 0
        for i in range(8):
            mask = 0x80 >> i
            if not first & mask:
                return value | ((first & (mask - 1)) << (8 * i))
            value |= self.byte() << (8 * i)
        return value

    def count(self, what: str) -> int:
        """A number that says how many items follow: each takes at least a bit of the header, so one larger than
        the header is long is a damaged header, not a list to allocate."""
        n = self.number()
        if n > 8 * len(self._data):
            raise ValueError(f"{self._url}: the 7z header says {n} {what}, more than its {len(self._data)} bytes "
                             "can describe")
        return n

    def bits(self, n: int) -> list[bool]:
        """A bit vector of n items, the first in the high bit of the first byte."""
        packed = self.take((n + 7) // 8)
        return [bool(packed[i >> 3] & (0x80 >> (i & 7))) for i in range(n)]

    def digests(self, n: int) -> list[int | None]:
        """The CRC32s of n streams: those the archive defines, None for the others."""
        defined = [True] * n if self.byte() else self.bits(n)
        return [struct.unpack("<I", self.take(4))[0] if d else None for d in defined]

    def unknown(self, kind: int, where: str) -> ValueError:
        return ValueError(f"{self._url}: property 0x{kind:02x} in the 7z header's {where} is not one this reader "
                          "knows")


def _streams(r: _Fields, url: str) -> tuple[list[_Folder], list[list[tuple[int, int | None]]]]:
    """A StreamsInfo structure: the folders, and for each folder the (size, CRC32) of the streams packed in it,
    in the order they lie in its unpacked stream."""
    pack_pos, pack_sizes = 0, []
    # per folder: its coders, whether it is plain, how many packed streams it takes and outputs it has, and
    # which output is the folder's own
    parsed: list[tuple[list[tuple[bytes, bytes]], bool, int, int, int]] = []
    out_sizes: list[list[int]] = []
    folder_crcs: list[int | None] = []
    counts: list[int] | None = None
    sub_sizes: list[list[int]] | None = None
    sub_crcs: list[int | None] | None = None
    kind = r.byte()
    if kind == PACK_INFO:
        pack_pos, n = r.number(), r.count("packed streams")
        while (kind := r.byte()) != END:
            if kind == SIZE:
                pack_sizes = [r.number() for _ in range(n)]
            elif kind == CRC:
                r.digests(n)
            else:
                raise r.unknown(kind, "PackInfo")
        if len(pack_sizes) != n:
            raise ValueError(f"{url}: the 7z header gives no sizes for its {n} packed streams")
        kind = r.byte()
    if kind == UNPACK_INFO:
        if r.byte() != FOLDER:
            raise ValueError(f"{url}: the 7z header's UnpackInfo does not start with its folders")
        n = r.count("folders")
        if r.byte():
            raise ValueError(f"{url}: the 7z header keeps its folders in an external stream, which this reader "
                             "does not follow")
        for _ in range(n):
            coders, ins, outs = [], 0, 0
            for _ in range(r.count("coders")):
                flags = r.byte()
                if flags & 0xC0:
                    raise ValueError(f"{url}: a coder with flags 0x{flags:02x} (alternative methods) in the 7z "
                                     "header")
                codec = r.take(flags & 0x0F)
                i, o = (r.count("coder inputs"), r.count("coder outputs")) if flags & 0x10 else (1, 1)
                coders.append((codec, r.take(r.number()) if flags & 0x20 else b""))
                ins, outs = ins + i, outs + o
            if not outs:
                raise ValueError(f"{url}: a folder without coders in the 7z header")
            bound = [(r.number(), r.number())[1] for _ in range(outs - 1)]      # (in index, out index) pairs
            packed = ins - (outs - 1)
            if packed < 1:
                raise ValueError(f"{url}: a folder with {ins} coder inputs and {outs} outputs in the 7z header")
            if packed > 1:
                for _ in range(packed):
                    r.number()
            free = [o for o in range(outs) if o not in bound]       # the output no coder takes in: the folder's
            if len(free) != 1:
                raise ValueError(f"{url}: a folder whose coders leave {len(free)} outputs unbound in the 7z header")
            parsed.append((coders, len(coders) == 1 and ins == 1 and outs == 1, packed, outs, free[0]))
        if r.byte() != UNPACK_SIZES:
            raise ValueError(f"{url}: the 7z header's UnpackInfo has no unpack sizes after its folders")
        out_sizes = [[r.number() for _ in range(f[3])] for f in parsed]
        folder_crcs = [None] * n
        while (kind := r.byte()) != END:
            if kind != CRC:
                raise r.unknown(kind, "UnpackInfo")
            folder_crcs = r.digests(n)
        kind = r.byte()
    sizes = [out[f[4]] for f, out in zip(parsed, out_sizes)]        # each folder's unpacked size
    if kind == SUBSTREAMS:
        kind = r.byte()
        if kind == STREAM_COUNTS:
            counts = [r.count("streams in a folder") for _ in parsed]
            kind = r.byte()
        counts = counts if counts is not None else [1] * len(parsed)
        if kind == SIZE:
            sub_sizes = []
            for count, size in zip(counts, sizes):
                first = [r.number() for _ in range(count - 1)]
                sub_sizes.append(first + [size - sum(first)] if count else [])
            kind = r.byte()
        unknown = sum(c for c, crc in zip(counts, folder_crcs) if not (c == 1 and crc is not None))
        while kind != END:
            if kind != CRC:
                raise r.unknown(kind, "SubStreamsInfo")
            sub_crcs = r.digests(unknown)
            kind = r.byte()
        kind = r.byte()
    if kind != END:
        raise r.unknown(kind, "StreamsInfo")
    counts = counts if counts is not None else [1] * len(parsed)
    if sub_sizes is None:
        if any(c > 1 for c in counts):
            raise ValueError(f"{url}: the 7z header packs several streams in a folder without their sizes")
        sub_sizes = [[size] * c for c, size in zip(counts, sizes)]
    if any(s < 0 for sub in sub_sizes for s in sub):
        raise ValueError(f"{url}: the 7z header's stream sizes are larger than their folder")
    crcs = iter(sub_crcs if sub_crcs is not None else [])
    folders, streams, offset, k = [], [], START + pack_pos, 0
    for (coders, plain, packed, _, _), size, crc, count, sub in zip(parsed, sizes, folder_crcs, counts, sub_sizes):
        if k + packed > len(pack_sizes):
            raise ValueError(f"{url}: the 7z header's folders name more packed streams than it lists")
        folders.append(_Folder(tuple(coders), plain, offset, pack_sizes[k], size, crc))
        offset, k = offset + sum(pack_sizes[k:k + packed]), k + packed
        if count == 1 and crc is not None:
            streams.append([(sub[0], crc)])
        else:
            streams.append([(s, next(crcs, None)) for s in sub])
    return folders, streams


def _decoder(folder: _Folder, url: str) -> lzma.LZMADecompressor | None:
    """What unpacks the folder's packed stream; None for a stored (Copy) folder."""
    codec, props = folder.coders[0] if folder.plain else (b"", b"")
    if codec == COPY:
        return None
    if codec == LZMA2 and len(props) == 1 and props[0] <= 40:
        size = 0xFFFFFFFF if props[0] == 40 else (2 | (props[0] & 1)) << (props[0] // 2 + 11)
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA2, "dict_size": size}])
    if codec == LZMA1 and len(props) == 5 and props[0] < 225:
        size = max(struct.unpack("<I", props[1:])[0], 4096)
        return lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{
            "id": lzma.FILTER_LZMA1, "dict_size": size, "lc": props[0] % 9, "lp": props[0] // 9 % 5,
            "pb": props[0] // 45}])
    raise ValueError(f"{url}: a 7z folder packed with the coders "
                     f"{[(c.hex(), p.hex()) for c, p in folder.coders]} (codec id, properties); this reader "
                     "unpacks a folder of one coder, Copy (00), LZMA (030101) or LZMA2 (21): no filter chains "
                     "(BCJ, Delta), no PPMd, BZip2, Deflate or AES-encrypted folders")


def _unpacked(parts: _Parts, folder: _Folder, url: str) -> bytes:
    """The whole unpacked stream of a small folder (the packed 7z header)."""
    decoder = _decoder(folder, url)
    packed = parts.exact(folder.offset, folder.packed)
    if decoder is None:
        return packed[:folder.size]
    try:
        out = decoder.decompress(packed, folder.size)
    except lzma.LZMAError as e:
        raise ValueError(f"{url}: the 7z folder at byte {folder.offset} does not unpack: {e}") from e
    if len(out) != folder.size:
        raise ValueError(f"{url}: the 7z folder at byte {folder.offset} ends before its {folder.size} unpacked "
                         "bytes")
    return out


def _archive(parts: _Parts, url: str) -> tuple[list[_Folder], list[_Member]]:
    """The folders of a 7z archive and its members that have bytes (directories and empty files have none), in
    the archive's order."""
    start = parts.exact(0, START)
    if start[:6] != SIGNATURE:
        raise ValueError(f"{url}: not a 7z archive: header={start[:8]!r}. An archive in several volumes takes "
                         "the url of every volume, the first (.001) first")
    if len(start) < START or zlib.crc32(start[12:]) != struct.unpack("<I", start[8:12])[0]:
        raise ValueError(f"{url}: the 7z signature header fails its CRC")
    offset, size, crc = struct.unpack("<QQI", start[12:])
    if size > HEADER_MAX:
        raise ValueError(f"{url}: a 7z header of {size} bytes, more than the {HEADER_MAX} this reader takes")
    if START + offset + size > parts.size:
        raise ValueError(f"{url}: the 7z header lies at bytes {START + offset} to {START + offset + size}, and "
                         f"the {len(parts.urls)} url(s) given hold {parts.size} bytes: an archive in several "
                         "volumes takes the url of every volume (.001, .002, ... to the last), in order")
    header = parts.exact(START + offset, size)
    if zlib.crc32(header) != crc:
        raise ValueError(f"{url}: the 7z header at byte {START + offset} fails its CRC (volumes missing between "
                         "the first and the last, or out of order, or a damaged archive)")
    if not header:
        return [], []           # an empty archive
    for _ in range(NESTED):     # a packed header unpacks to the header, which may be packed again
        r = _Fields(header, url)
        kind = r.byte()
        if kind == HEADER:
            break
        if kind != ENCODED_HEADER:
            raise ValueError(f"{url}: the 7z header starts with property 0x{kind:02x}, not a header")
        folders, _ = _streams(r, url)
        if len(folders) != 1 or folders[0].size > HEADER_MAX or folders[0].packed > HEADER_MAX:
            raise ValueError(f"{url}: a packed 7z header in {len(folders)} folders or of more than "
                             f"{HEADER_MAX} bytes")
        header = _unpacked(parts, folders[0], url)
        if folders[0].crc is not None and zlib.crc32(header) != folders[0].crc:
            raise ValueError(f"{url}: the unpacked 7z header fails its CRC")
    else:
        raise ValueError(f"{url}: a 7z header packed more than {NESTED - 1} times over")
    folders, streams, names, empty = [], [], None, None
    kind = r.byte()
    if kind == ARCHIVE_PROPERTIES:
        while r.byte() != END:
            r.take(r.number())
        kind = r.byte()
    if kind == ADDITIONAL_STREAMS:
        _streams(r, url)
        kind = r.byte()
    if kind == MAIN_STREAMS:
        folders, streams = _streams(r, url)
        kind = r.byte()
    if kind == FILES:
        n = r.count("files")
        while (kind := r.byte()) != END:
            body = _Fields(r.take(r.number()), url)
            if kind == EMPTY_STREAM:
                empty = body.bits(n)
            elif kind == NAMES:
                if body.byte():
                    raise ValueError(f"{url}: the 7z header keeps its file names in an external stream, which "
                                     "this reader does not follow")
                names = body.rest().decode("utf-16-le", "replace").split("\0")[:-1]
        if names is None or len(names) != n:
            raise ValueError(f"{url}: the 7z header lists {n} files and "
                             f"{'no' if names is None else len(names)} names")
        kind = r.byte()
    if kind != END:
        raise ValueError(f"{url}: property 0x{kind:02x} where the 7z header should end")
    filled = [name for name, e in zip(names or [], empty or [False] * len(names or [])) if not e]
    places = []
    for f, sub in enumerate(streams):
        at = 0
        for size, crc in sub:
            places.append((f, at, size, crc))
            at += size
    if len(filled) != len(places):
        raise ValueError(f"{url}: the 7z header lists {len(filled)} files with bytes and {len(places)} streams")
    if any(f.offset + f.packed > parts.size for f in folders):
        raise ValueError(f"{url}: a 7z folder ends after the {parts.size} bytes of the url(s) given")
    return folders, [_Member(name, *place) for name, place in zip(filled, places)]


def _chunk(head: bytes) -> tuple[int, int, bool] | None:
    """What the 6 bytes at an LZMA2 chunk's start say: (its packed length with the header, its unpacked length,
    whether it starts with an empty dictionary and so needs nothing before it); None when they cannot be a
    chunk's header."""
    control = head[0]
    if control < 0x80:              # a stored chunk; 1 empties the dictionary first, 2 does not
        if control not in (1, 2):
            return None
        size = int.from_bytes(head[1:3], "big") + 1
        return 3 + size, size, control == 1
    if control >= 0xC0 and (head[5] > 224 or head[5] % 9 + head[5] // 9 % 5 > 4):    # new lc, lp, pb
        return None
    return (5 + (control >= 0xC0) + int.from_bytes(head[3:5], "big") + 1,
            ((control & 0x1F) << 16 | int.from_bytes(head[1:3], "big")) + 1, control >= 0xE0)


class _Run:
    """A folder's unpacked stream from one place a decoder can start at, read forward."""

    def __init__(self, parts: _Parts, folder: _Folder, url: str, at: int, pos: int | None):
        self._parts, self._decoder = parts, _decoder(folder, url)
        self._at, self._end = at, folder.offset + folder.packed
        self.start = at             # where in the archive it began
        self.pos = pos              # of the next byte `take` gives, in the folder's unpacked stream, once known
        self.buf = bytearray()      # unpacked and not yet taken

    def peek(self, n: int) -> bytearray:
        """The bytes not yet taken, at least n of them unless the packed stream ends first."""
        d = self._decoder
        while len(self.buf) < n and not d.eof:
            data = b""
            if d.needs_input:
                data = self._parts.read(self._at, min(FEED, self._end - self._at))
                if not data:
                    break
                self._at += len(data)
            self.buf += d.decompress(data, max(n - len(self.buf), FEED))
        return self.buf

    def take(self, n: int) -> bytes:
        out = bytes(self.peek(n)[:n])
        del self.buf[:n]
        self.pos += len(out)
        return out


_LOCK = threading.RLock()       # one read at a time: a store's decoders and kept members are one state
_STORES: "OrderedDict[tuple, _Store]" = OrderedDict()       # the archives last opened, by io and urls


class _Store:
    """One archive: its header, the places in its folders a decoder can start at that were found so far, the
    decoders that stopped last and the members read last. The arrays of a job share it."""

    def __init__(self, urls: tuple[str, ...], io: IO):
        self.io, self.url = io, urls[0]         # io is held so that its id stays this store's
        self.parts = _Parts(urls, io)
        self.folders, self.members = _archive(self.parts, self.url)
        self.first = [0] * (len(self.folders) + 1)      # index of each folder's first member
        for m in self.members:
            self.first[m.folder + 1] += 1
        for k in range(len(self.folders)):
            self.first[k + 1] += self.first[k]
        # per folder: (offset in its unpacked stream, offset in the archive) of the starts known, in order
        self._starts: dict[int, list[tuple[int, int]]] = {}
        self._tables: dict[int, dict[tuple[int, int | None], list[int]]] = {}
        self._runs: OrderedDict[int, _Run] = OrderedDict()
        self._kept: OrderedDict[int, bytes] = OrderedDict()
        self.probes = 0             # guesses made so far, for whoever measures

    def _expected(self, folder: _Folder) -> int:
        """The unpacked bytes between two chunks with an empty dictionary as 7-Zip writes them: four dictionary
        sizes, at least 1 MiB and at most 256 MiB. It only says where to look and when to stop looking."""
        props = folder.coders[0][1]
        size = 0xFFFFFFFF if props[0] == 40 else (2 | (props[0] & 1)) << (props[0] // 2 + 11)
        return min(max(4 * size, 1 << 20), 1 << 28)

    def _table(self, k: int) -> dict[tuple[int, int | None], list[int]]:
        """(size, CRC32) of the folder's members to their indices; empty when a start in this folder cannot be
        told by them (a member without a CRC32, or one too large to unpack for a guess)."""
        if k not in self._tables:
            table: dict[tuple[int, int | None], list[int]] = {}
            for i in range(self.first[k], self.first[k + 1]):
                table.setdefault((self.members[i].size, self.members[i].crc), []).append(i)
            if any(crc is None or size > BIG for size, crc in table):
                table = {}
            self._tables[k] = table
        return self._tables[k]

    def _resets(self, k: int, at: int, end: int) -> Iterator[int]:
        """The chunks with an empty dictionary that start in bytes [at, end) of the archive, inside folder k's
        LZMA2 stream, in order. Any SPAN bytes hold a chunk's start; it is the first place from which CHAIN
        headers follow one another (or reach the folder's end mark). A place that only looks like one is
        possible, so the caller checks what it unpacks."""
        folder = self.folders[k]
        last = folder.offset + folder.packed - 1         # the stream's end mark, a zero byte
        window = self.parts.read(at, min(SPAN, end - at) + 6)
        for q in range(at, min(at + SPAN, end)):
            head = window[q - at:q - at + 6]
            if len(head) < 6 or _chunk(head) is None:
                continue
            pos, good = q, 0
            while good < CHAIN and pos < last:
                step = _chunk(self.parts.read(pos, 6).ljust(6, b"\0"))
                if step is None or pos + step[0] > last:
                    break
                pos, good = pos + step[0], good + 1
            if good == CHAIN or (pos == last and self.parts.read(pos, 1) == b"\0"):
                break
        else:
            return
        pos = q
        while pos < min(end, last):
            step = _chunk(self.parts.read(pos, 6).ljust(6, b"\0"))
            if step is None or pos + step[0] > last:
                return
            if step[2]:
                yield pos
            pos += step[0]

    def _identify(self, k: int, at: int, low: int, high: int) -> _Run | None:
        """A run that starts at byte `at` of the archive with its place in folder k's unpacked stream, which
        lies between `low` and `high`; None when that cannot be told. The first member that starts in what
        unpacks from there is found by a TIFF's first bytes and the CRC32 the archive gives for a member of its
        size, and the members after it are compared in turn until one place in the folder is left."""
        table, folder = self._table(k), self.folders[k]
        sizes = sorted({size for size, _ in table})
        run = _Run(self.parts, folder, self.url, at, None)

        def member(q: int) -> tuple[int, int] | None:
            """(size, CRC32) of the member that starts at byte q of the run, if it is one of the folder's."""
            crc, done = 0, 0
            for size in sizes:
                buf = run.peek(q + size)
                if len(buf) < q + size:
                    return None
                crc, done = zlib.crc32(memoryview(buf)[q + done:q + size], crc), size
                if (size, crc) in table:
                    return size, crc
            return None

        try:
            head = bytes(run.peek(sizes[-1] + 4)[:sizes[-1] + 4])
            hits = sorted(m.start() for magic in TIFF for m in re.finditer(re.escape(magic), head))
            for q in hits:
                found = member(q)
                if found is None:
                    continue
                # a start at byte q of the run for member i puts the run at i's offset less q
                left = [i for i in table[found] if low < self.members[i].offset - q < high
                        and (q == 0 or i > self.first[k] and q <= self.members[i - 1].size)]
                end, n = q + found[0], 1
                while len(left) > 1 and n < MATCHED:
                    found = member(end)
                    if found is None:
                        break
                    left = [i for i in left if i + n < self.first[k + 1]
                            and (self.members[i + n].size, self.members[i + n].crc) == found]
                    end, n = end + found[0], n + 1
                if len(left) == 1:
                    run.pos = self.members[left[0]].offset - q
                    return run
                return None
        except lzma.LZMAError:
            pass
        return None

    def _locate(self, k: int, target: int) -> tuple[int, int]:
        """The start to unpack from for byte `target` of folder k's unpacked stream: (offset in the unpacked
        stream, offset in the archive). The folder's first byte is one. Others are looked for: a packed position
        is guessed from the known starts on either side, the first chunk with an empty dictionary after it is
        found and placed, and the guess is made again between closer starts until one lies shortly before the
        target or nothing is left to look at."""
        folder = self.folders[k]
        starts = self._starts.setdefault(k, [(0, folder.offset)])
        if folder.coders[0][0] != LZMA2 or not self._table(k):
            return starts[0]
        expected = self._expected(folder)
        near = expected + expected // 2
        j = bisect_right(starts, (target, 1 << 62))
        lo = starts[j - 1]
        hi = starts[j] if j < len(starts) else (folder.size, folder.offset + folder.packed)
        a, b, tries = lo[1] + 1, hi[1], 0       # starts not known yet lie in bytes [a, b) of the archive
        while target - lo[0] > near and b - a > 6 and tries < PROBES:
            aim = max(target - expected, lo[0])
            guess = lo[1] + (hi[1] - lo[1]) * (aim - lo[0]) // max(hi[0] - lo[0], 1)
            if tries % 3 == 2:                  # every third guess halves what is left, whatever the densities
                guess = (a + b) // 2
            guess, tries, run = min(max(guess, a), b - 1), tries + 1, None
            self.probes += 1
            for n, at in enumerate(self._resets(k, guess, b)):
                run = self._identify(k, at, lo[0], hi[0])
                if run is not None or n == 2:
                    break
            if run is None or run.pos > target:
                if run is not None:
                    hi = (run.pos, run.start)
                    insort(starts, hi)
                b = guess
            else:
                lo = (run.pos, run.start)
                insort(starts, lo)
                self._hold(k, run)
                a = run.start + 1
        return lo

    def _hold(self, k: int, run: _Run) -> None:
        self._runs[k] = run
        self._runs.move_to_end(k)
        while len(self._runs) > LIVE:
            self._runs.popitem(last=False)

    def _keep(self, i: int, data: bytes) -> None:
        self._kept[i] = data
        self._kept.move_to_end(i)
        while len(self._kept) > 1 and sum(len(d) for d in self._kept.values()) > KEPT:
            self._kept.popitem(last=False)

    def member(self, i: int) -> bytes:
        """Member i as stored: its size and CRC32 are the archive's, or this raises."""
        with _LOCK:
            if i in self._kept:
                self._kept.move_to_end(i)
                return self._kept[i]
            m = self.members[i]
            folder = self.folders[m.folder]
            _decoder(folder, self.url)          # raises for a folder this reader does not unpack
            if folder.coders[0][0] == COPY:
                data = self.parts.read(folder.offset + m.offset, m.size)
                self._check(i, data)
                self._keep(i, data)
                return data
            near = self._expected(folder) * 3 // 2 if folder.coders[0][0] == LZMA2 else 0
            run = self._runs.get(m.folder)
            if run is None or run.pos is None or not 0 <= m.offset - run.pos <= near:
                pos, at = self._locate(m.folder, m.offset)
                run = self._runs.get(m.folder)
                if run is None or run.pos is None or not 0 <= m.offset - run.pos <= m.offset - pos:
                    run = _Run(self.parts, folder, self.url, at, pos)
            self._hold(m.folder, run)
            # the members passed whole on the way are kept as well: they were paid for
            j = bisect_right(self.members, run.pos, self.first[m.folder], i + 1, key=lambda x: x.offset) - 1
            try:
                for j in range(j, i + 1):
                    mj = self.members[j]
                    if run.pos > mj.offset:         # the run began inside this member
                        while run.pos < mj.offset + mj.size and run.take(min(PIECE, mj.offset + mj.size - run.pos)):
                            pass
                        continue
                    data = run.take(mj.size)
                    self._check(j, data)
                    self._keep(j, data)
            except lzma.LZMAError as e:
                self._runs.pop(m.folder, None)
                raise ValueError(f"{self.url}: the 7z folder at byte {folder.offset} does not unpack at member "
                                 f"{mj.name!r}: {e}") from e
            return data

    def _check(self, i: int, data: bytes) -> None:
        m = self.members[i]
        if len(data) != m.size or (m.crc is not None and zlib.crc32(data) != m.crc):
            self._runs.pop(m.folder, None)
            raise ValueError(f"{self.url}: member {m.name!r} unpacks to {len(data)} bytes with CRC32 "
                             f"{zlib.crc32(data):08x}, and the archive gives {m.size} bytes and "
                             f"{'no CRC32' if m.crc is None else format(m.crc, '08x')}: the archive is damaged, "
                             "or a volume is another archive's")


def _series(data: bytes, name: str, url: str) -> tuple[tifffile.TiffFile, tifffile.TiffPageSeries, bool]:
    """The open TIFF of a member with its one image and whether that is a single plane."""
    if data[:4] not in TIFF:
        raise ValueError(f"{url}: member {name!r} is not a TIFF: it starts with {data[:8]!r}")
    tif = tifffile.TiffFile(stdio.BytesIO(data))
    series = tif.series
    s = series[0] if series else None
    if len(series) == 1 and s.axes == "YX":
        return tif, s, True
    if len(series) == 1 and len(s.shape) == 3 and s.axes[1:] == "YX" and s.axes[0] in "ZQI":
        return tif, s, False
    found = [(x.axes, tuple(x.shape)) for x in series]
    tif.close()
    raise ValueError(f"{url}: member {name!r} holds {found} (axes and shape of each image). This reader takes a "
                     "grey stack: one image whose pages are (Y, X) planes along an axis the file calls Z or "
                     "does not name; no colour samples, channels or time")


def _layout(data: bytes, name: str, url: str) -> tuple[tuple[int, int, int], np.dtype]:
    tif, s, flat = _series(data, name, url)
    with tif:
        shape = ((1,) if flat else ()) + tuple(int(n) for n in s.shape)
        return shape, np.dtype(s.dtype).newbyteorder("=")


class _Stacks:
    """The planes of the chosen members, member after member, as z."""

    def __init__(self, store: _Store, chosen: list[int], shape: tuple[int, int, int], dtype: np.dtype,
                 threshold: float | None):
        self._store, self._chosen, self._each, self._threshold = store, chosen, shape, threshold
        self.axes = "zyx"
        self.shape = (len(chosen) * shape[0], shape[1], shape[2])
        self.dtype = dtype
        self.voxel_size_nm = None
        self.access = "plane"
        self._volumes: OrderedDict[int, np.ndarray] = OrderedDict()

    def _volume(self, n: int) -> np.ndarray:
        with _LOCK:
            if n in self._volumes:
                self._volumes.move_to_end(n)
                return self._volumes[n]
            store, i = self._store, self._chosen[n]
            name = store.members[i].name
            tif, s, flat = _series(store.member(i), name, store.url)
            with tif:
                vol = s.asarray()
            vol = vol[None] if flat else vol
            if vol.shape != self._each:
                raise ValueError(f"{store.url}: member {name!r} is a stack of shape {vol.shape} (z, y, x), and "
                                 f"the array's members are {self._each}, as the members read at open are. "
                                 "Choose members of one shape with `members`")
            if self._threshold is not None:
                out = (vol > self._threshold).astype(self.dtype)
            else:
                out = vol.astype(self.dtype)
                if not np.can_cast(vol.dtype, self.dtype, "safe") and not np.array_equal(out, vol):
                    odd = np.count_nonzero((vol != 0) & (vol != 1))
                    raise ValueError(
                        f"{store.url}: member {name!r} is {vol.dtype} with values from {vol.min()} to {vol.max()} "
                        f"({np.count_nonzero(out != vol)} of its {vol.size} are not ones {self.dtype} holds, "
                        f"{odd} are neither 0 nor 1), and the array is {self.dtype}, by the members read at open "
                        "or by `dtype`. For masks stored partly as floats, `threshold: t` presents every member "
                        "as 1 where its value is above t and 0 elsewhere; or `dtype` names a type that holds "
                        "every member's values")
            self._volumes[n] = out
            while len(self._volumes) > 4:
                self._volumes.popitem(last=False)
            return out

    def read(self, region: Region) -> np.ndarray:
        if set(region) - set("zyx"):
            raise ValueError(f"region names the axes {sorted(region)}; the array's are z, y, x")
        index, drop = [], []
        for axis, n in zip("zyx", self.shape):
            sel = region.get(axis, slice(None))
            if isinstance(sel, slice):
                index.append(range(*sel.indices(n)))
                drop.append(slice(None))
            else:
                i = int(sel) + (n if int(sel) < 0 else 0)
                if not 0 <= i < n:
                    raise IndexError(f"{axis} = {sel} is outside the array's {n}")
                index.append(range(i, i + 1))
                drop.append(0)
        zs, ys, xs = index
        out = np.empty((len(zs), len(ys), len(xs)), self.dtype)
        rows, cols = np.asarray(ys, dtype=np.intp)[:, None], np.asarray(xs, dtype=np.intp)[None, :]
        for j, z in enumerate(zs):
            n, p = divmod(z, self._each[0])
            out[j] = self._volume(n)[p][rows, cols]
        return out[tuple(drop)]


def _holds(members: list[_Member]) -> str:
    """What an archive holds, for an error: the members of each extension in each directory, with one name."""
    kinds: Counter = Counter()
    example: dict[tuple[str, str], str] = {}
    for m in members:
        where, _, base = m.name.rpartition("/")
        key = (where, "." + base.rpartition(".")[2] if "." in base else "(no extension)")
        kinds[key] += 1
        example.setdefault(key, m.name)
    lines = [f"{n} {ext} in {where + '/' if where else 'its root'} (e.g. {example[where, ext]!r})"
             for (where, ext), n in sorted(kinds.items())]
    more = [f"... and {len(lines) - SHOWN} more kinds"] if len(lines) > SHOWN else []
    return "; ".join(lines[:SHOWN] + more)


def _volumes(urls: tuple[str, ...]) -> tuple[str, ...]:
    """The urls in the order of their volumes: by the number a volume's name ends with (.001, .002, ...)."""
    for url in urls:
        if "::" in url:
            raise ValueError(f"{url}: this reader takes the plain url of the archive, or of each of its volumes; "
                             "<url>::<member> is a zip member's address. The members are chosen with `members`")
    numbers = [re.search(r"\.(\d+)$", url.split("?")[0]) for url in urls]
    if len(urls) > 1 and all(numbers):
        return tuple(url for _, url in sorted(zip([int(n.group(1)) for n in numbers], urls)))
    return tuple(urls)


def open_array(src: Source, io: IO) -> Array:
    urls = _volumes(tuple(src.urls))
    with _LOCK:
        key = (id(io), urls)
        store = _STORES.get(key)
        if store is None:
            store = _STORES[key] = _Store(urls, io)
            while len(_STORES) > 2:
                _STORES.popitem(last=False)
        _STORES.move_to_end(key)
        url, pattern = store.url, src.params.get("members")
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{url}: `members` is needed, a glob over the member names. The archive holds "
                             f"{len(store.members)} members: {_holds(store.members)}")
        chosen = sorted((i for i, m in enumerate(store.members) if fnmatchcase(m.name, pattern)),
                        key=lambda i: store.members[i].name)
        if not chosen:
            raise ValueError(f"{url}: `members` {pattern!r} matches none of the archive's {len(store.members)} "
                             f"members: {_holds(store.members)}")
        # One member of each size is read: where members of one size hold stacks of one shape and type (plain
        # stacks, not compressed) that states the array, and every member is compared with it when it is read.
        # The one read is the nearest to its folder's first byte, which costs least.
        first: dict[int, int] = {}
        for i in chosen:
            m = store.members[i]
            if m.size not in first or m.offset < store.members[first[m.size]].offset:
                first[m.size] = i
        if len(first) > SIZES:
            raise ValueError(f"{url}: the {len(chosen)} members that `members` {pattern!r} matches have "
                             f"{len(first)} different sizes ({min(first)} to {max(first)} bytes). This reader "
                             f"reads one member of each size at open and takes at most {SIZES} sizes: it is for "
                             "stacks stored plain, where a size is a shape and a type")
        found = {i: _layout(store.member(i), store.members[i].name, url) for i in first.values()}
        said = "; ".join(f"{sum(store.members[j].size == store.members[i].size for j in chosen)} of "
                         f"{store.members[i].size} bytes, {shape} {dtype} in {store.members[i].name!r}"
                         for i, (shape, dtype) in sorted(found.items()))
        if len({shape for shape, _ in found.values()}) > 1:
            raise ValueError(f"{url}: the members that `members` {pattern!r} matches differ in shape (z, y, x): "
                             f"{said}. An array takes members of one shape")
        dtype = np.result_type(*[d for _, d in found.values()])
        if src.params.get("dtype") is not None:
            try:
                dtype = np.dtype(src.params["dtype"])
            except TypeError as e:
                raise ValueError(f"{url}: `dtype` {src.params['dtype']!r} is not a numpy type. The members "
                                 f"are: {said}") from e
            if dtype.kind not in "biuf":
                raise ValueError(f"{url}: `dtype` {dtype} is not a number type. The members are: {said}")
        threshold = src.params.get("threshold")
        if threshold is not None:
            if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or threshold != threshold:
                raise ValueError(f"{url}: `threshold` {threshold!r} is not a number. The members are: {said}")
            dtype = np.dtype(src.params.get("dtype") or "uint8")
            if dtype.kind not in "biu":
                raise ValueError(f"{url}: `threshold` gives 0 and 1, and `dtype` {dtype} is not an integer or "
                                 "boolean type")
        return _Stacks(store, chosen, next(iter(found.values()))[0], dtype, threshold)
