"""One colour whole-slide TIFF (JPEG tiles or strips, RGB) that is a member of a large solid 7z archive, as cyx.

Nothing is fetched whole: the archive is read by range and its header is parsed here over the standard library's
`lzma`. 7-Zip packs an LZMA2 folder in blocks of four dictionary sizes, each of which unpacks on its own, so byte
T of a folder's unpacked stream lies in block T // B. The archive does not say where a block starts in the packed
bytes. `_Store._place` guesses, finds the chunk boundaries there and the first block start after them, and
`_Store._which` tells which block it is from what the TIFF says must lie in it: a member's first bytes, the IFD
the TIFF header points to, or the first and last bytes of the JPEG tiles the IFD lists. A block that none of
these tells is counted from one that is known, by walking the chunk headers between them. A region read unpacks
the blocks its tiles lie in, up to the last tile, and decodes those tiles only.
"""
import io as stdio
import lzma
import re
import struct
import threading
import zlib
from bisect import bisect_right
from collections import Counter, OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO, Callable, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 23                 # packed bytes are asked for in aligned pieces of this size: one request each
AHEAD = 1 << 24                 # packed bytes asked for at once where more than a piece will be needed
FEED = 1 << 18                  # packed bytes given to a decoder at a time
SPAN = (1 << 16) + 6            # the longest LZMA2 chunk with its header: any such run of bytes holds a chunk start
CHAIN = 24                      # chunk headers that must follow one another before a chunk start is believed
PREFIX = 1 << 22                # unpacked bytes at a block's start in which known tiles are looked for
SAMPLE = 2 << 20                # packed bytes whose chunk headers say how far the bytes there unpack
SAMPLES = 12                    # places at most where that is asked, to guess one block's place
PROBES = 12                     # guesses at one block's place before it is counted from a known block
WALK = 6                        # blocks at most that are walked through to count to a block from a known one
BLOCKS = 3                      # unpacked blocks kept, per archive (each up to four dictionary sizes)
TILES = 64                      # decoded tiles kept, per slide
SHOWN = 12                      # lines of an error's listing
MICRO = 10_000.0                # nm: the largest pixel taken for a scan's (2540 pixels per inch)
TIFF = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
Region = dict[str, int | slice]
# property ids of the 7z header (7zFormat.txt)
(END, HEADER, ARCHIVE_PROPERTIES, ADDITIONAL_STREAMS, MAIN_STREAMS, FILES, PACK_INFO, UNPACK_INFO, SUBSTREAMS,
 SIZE, CRC, FOLDER, UNPACK_SIZES, STREAM_COUNTS, EMPTY_STREAM, EMPTY_FILE, ANTI, NAMES) = range(0x12)
ENCODED_HEADER = 0x17
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"      # the codec ids this reader knows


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

    def read(self, at: int, n: int, ahead: int = AHEAD) -> bytes:
        """As `exact`, through aligned pieces of PIECE bytes of which the last few are held. A piece that is not
        held is asked for together with those after it, up to `ahead` bytes on: `io` asks for them at once, and
        a host that is slow per request (a redirect to a signed url each time) is asked less often."""
        out, end = [], min(at + n, self.size)
        while at < end:
            k = at // PIECE
            piece = self._pieces.get(k)
            if piece is None:
                last = (min(max(end, at + min(ahead, 4 * PIECE)), self.size) - 1) // PIECE
                data = self.exact(k * PIECE, (last - k + 1) * PIECE)
                for j in range(k, last + 1):
                    self._pieces[j] = data[(j - k) * PIECE:(j - k + 1) * PIECE]
                    self._pieces.move_to_end(j)
                while len(self._pieces) > 12:
                    self._pieces.popitem(last=False)
                piece = self._pieces[k]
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


def _tiff_head(head: bytes, size: int) -> tuple[str, bool, int] | None:
    """(byte order, whether BigTIFF, offset of the first IFD) when the bytes start a TIFF of `size` bytes."""
    if head[:4] not in TIFF or len(head) < 16:
        return None
    order, big = "<" if head[:2] == b"II" else ">", head[2:4] in (b"+\0", b"\0+")
    if big and struct.unpack(order + "HH", head[4:8]) != (8, 0):
        return None
    at = struct.unpack(order + "Q", head[8:16])[0] if big else struct.unpack(order + "I", head[4:8])[0]
    return (order, big, at) if 8 <= at < size - 2 else None


def _ifd_like(buf: bytes, order: str, big: bool) -> bool:
    """Whether the bytes start as an IFD does: a count of entries, their tags ascending and of known types, the
    first of them a tag an image's IFD starts with. At least 4 entries must lie in the bytes."""
    width, at = (20, 8) if big else (12, 2)
    if len(buf) < at + 4 * width:
        return False
    n = struct.unpack(order + ("Q" if big else "H"), buf[:at])[0]
    if not 4 <= n <= 4096:
        return False
    seen = min(n, (len(buf) - at) // width)
    tags = [struct.unpack(order + "HH", buf[at + e * width:at + e * width + 4]) for e in range(seen)]
    return (tags[0][0] in (254, 255, 256) and all(a[0] < b[0] for a, b in zip(tags, tags[1:]))
            and all(1 <= kind <= 18 for _, kind in tags))


def _rate(data: bytes) -> float | None:
    """Unpacked bytes per packed byte of the LZMA2 chunks in some bytes of a stream, from their headers: the
    chunks from the first place where CHAIN headers follow one another to the bytes' end. None without one."""
    for q in range(min(SPAN, len(data))):
        pos, unpacked, good = q, 0, 0
        while pos + 6 <= len(data):
            step = _chunk(data[pos:pos + 6])
            if step is None:
                break
            pos, unpacked, good = pos + step[0], unpacked + step[1], good + 1
        if good >= CHAIN and pos + 6 > len(data):
            return unpacked / (pos - q)
    return None


class _Block:
    """One block of a folder's LZMA2 stream, unpacked from its first chunk as far as it was asked for."""

    def __init__(self, parts: _Parts, folder: _Folder, url: str, at: int, limit: int):
        self._parts, self._decoder = parts, _decoder(folder, url)
        self._at, self._end = at, folder.offset + folder.packed
        self._ratio = folder.packed / max(folder.size, 1)
        self.start = at             # where in the archive it begins
        self.limit = limit          # its unpacked length at most
        self.buf = bytearray()

    def upto(self, n: int) -> bytearray:
        """The block's unpacked bytes, at least n of them unless it is shorter."""
        d, n = self._decoder, min(n, self.limit)
        while len(self.buf) < n and not d.eof:
            data = b""
            if d.needs_input:
                data = self._parts.read(self._at, min(FEED, self._end - self._at),
                                        int((n - len(self.buf)) * self._ratio))
                if not data:
                    break
                self._at += len(data)
            self.buf += d.decompress(data, n - len(self.buf))
        return self.buf


_LOCK = threading.RLock()       # one read at a time: a store's blocks and places are one state
_STORES: "OrderedDict[tuple, _Store]" = OrderedDict()       # the archives last opened, by io and urls


class _Store:
    """One archive: its header, where the blocks found so far start, the blocks unpacked last and the slides
    opened. The arrays of a job share it."""

    def __init__(self, urls: tuple[str, ...], io: IO):
        self.io, self.url = io, urls[0]         # io is held so that its id stays this store's
        self.parts = _Parts(urls, io)
        self.folders, self.members = _archive(self.parts, self.url)
        self.first = [0] * (len(self.folders) + 1)      # index of each folder's first member
        for m in self.members:
            self.first[m.folder + 1] += 1
        for k in range(len(self.folders)):
            self.first[k + 1] += self.first[k]
        self._known: dict[int, dict[int, int]] = {}     # folder -> block index -> where it starts in the archive
        self._blocks: OrderedDict[tuple[int, int], _Block] = OrderedDict()
        # folder -> (start, end) in its unpacked stream of the JPEG tiles of each slide opened, sorted
        self._marks: dict[int, list[tuple[np.ndarray, np.ndarray]]] = {}
        self.slides: dict[int, "_Slide"] = {}
        self.probes = 0             # guesses made so far, for whoever measures

    def span(self, f: int) -> int:
        """The unpacked length of a block of folder f, as 7-Zip cuts an LZMA2 stream: four dictionary sizes, at
        least 1 MiB and at most 256 MiB. Every walk from one block start to the next is compared with it."""
        folder = self.folders[f]
        if not folder.plain or folder.coders[0][0] != LZMA2:
            _decoder(folder, self.url)          # raises for a folder of other coders
            raise ValueError(f"{self.url}: a 7z folder packed with LZMA, which has no blocks to start at; this "
                             "reader reaches a member inside an LZMA2 folder (7-Zip's default) or a stored one")
        props = folder.coders[0][1]
        size = 0xFFFFFFFF if props[0] == 40 else (2 | (props[0] & 1)) << (props[0] // 2 + 11)
        return min(max(4 * size, 1 << 20), 1 << 28)

    def mark(self, f: int, starts: np.ndarray, ends: np.ndarray) -> None:
        """Tells the store where JPEG tiles lie in folder f: a block that holds some is told by them."""
        order = np.argsort(starts)
        self._marks.setdefault(f, []).append((starts[order], ends[order]))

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

    def _aim(self, f: int, low: int, k: int, top: int) -> int:
        """Where block k should start, counted from the known block `low`: the chunk headers at a few places
        between say how far the packed bytes there unpack (a slide's blank parts pack to a third of what its
        tissue does, so the folder's average is blocks off), and block k starts where that sums to its offset."""
        folder, span = self.folders[f], self.span(f)
        a = self._known[f][low]
        b = min(top, a + (k - low) * (span + (span >> 12)))     # a block packs to no more than its length
        n = min(SAMPLES, 2 * (k - low))
        step = (b - a) / n
        rates = [_rate(self.parts.exact(int(a + (i + 0.5) * step), SAMPLE)) for i in range(n)]
        mean = sum(r for r in rates if r) / max(sum(1 for r in rates if r), 1) or folder.size / folder.packed
        want, got = (k - low) * span, 0.0
        for i, rate in enumerate(rates):
            rate = rate or mean
            if got + rate * step >= want:
                return int(a + i * step + (want - got) / rate)
            got += rate * step
        return b

    def _next(self, f: int, pos: int) -> int:
        """Where the block after the one that starts at `pos` starts: the folder's end mark after the last one.
        The chunk headers between are walked, which reads the block's packed bytes."""
        folder, span = self.folders[f], self.span(f)
        last = folder.offset + folder.packed - 1
        at, done = pos, 0
        while at < last:
            step = _chunk(self.parts.read(at, 6, int((span - done) * folder.packed / max(folder.size, 1)))
                          .ljust(6, b"\0"))
            if step is None or at + step[0] > last:
                raise ValueError(f"{self.url}: no LZMA2 chunk at byte {at} of the archive")
            if step[2] and at != pos:
                break
            at, done = at + step[0], done + step[1]
        if done > span or (at < last and done != span):
            raise ValueError(f"{self.url}: a block of {done} unpacked bytes at byte {pos} of the archive, where "
                             f"7-Zip writes blocks of {span} (four dictionary sizes): this LZMA2 stream is not "
                             "cut where this reader looks for its blocks")
        return at

    def _hold(self, f: int, j: int, block: _Block) -> int:
        folder = self.folders[f]
        block.limit = min(self.span(f), folder.size - j * self.span(f))
        self._known[f][j] = block.start
        self._blocks[f, j] = block
        self._blocks.move_to_end((f, j))
        while len(self._blocks) > BLOCKS:
            self._blocks.popitem(last=False)
        return j

    def _which(self, f: int, at: int, k: int, low: int, high: int, top: int,
               test: Callable[[_Block], bool] | None, need: int) -> int | None:
        """The index of the block that starts at byte `at` of the archive, which is above `low` and below `high`
        (the block that starts at `top`); None when nothing tells it. `test` says whether it is block k."""
        span, folder = self.span(f), self.folders[f]
        block = _Block(self.parts, folder, self.url, at, span)
        try:
            buf = block.upto(PREFIX)
            for starts, ends in self._marks.get(f, []):         # three tiles in a row where a slide's IFD says
                for j in range(max(low + 1, int(starts[0]) // span), min(high, int(starts[-1]) // span + 1)):
                    i = int(np.searchsorted(starts, j * span))
                    picks = [(int(starts[n]) - j * span, int(ends[n]) - j * span)
                             for n in range(i, min(i + 3, len(starts)))]
                    if len(picks) == 3 and picks[-1][1] <= len(buf) and all(
                            buf[a:a + 2] == b"\xff\xd8" and buf[b - 2:b] == b"\xff\xd9" for a, b in picks):
                        return self._hold(f, j, block)
            for i in range(self.first[f], self.first[f + 1]):   # a member's first bytes where the archive says
                j, q = divmod(self.members[i].offset, span)
                if low < j < high and q + 16 <= max(need, PREFIX) and _tiff_head(
                        bytes(block.upto(q + 16)[q:q + 16]), self.members[i].size):
                    return self._hold(f, j, block)
            if test is not None and test(block):
                return self._hold(f, k, block)
            if high - k <= 2:               # shortly below a known block: count the blocks up to it
                pos = at
                for n in range(1, high - k + 2):
                    pos = self._next(f, pos)
                    if pos >= top:
                        return self._hold(f, high - n, block) if pos == top else None
        except (lzma.LZMAError, ValueError):
            pass                            # not a block start after all, or a damaged stream: not told
        return None

    def _place(self, f: int, k: int, test: Callable[[_Block], bool] | None, need: int) -> int:
        """Where block k of folder f starts in the archive. The folder's first byte is block 0. Others are
        looked for: a packed position is guessed between the known blocks on either side, half a block before
        where k should start, the first block start after it is found and told (`_which`), and the guess is
        made again between closer blocks or, where that start was not told, a block further out."""
        folder, span = self.folders[f], self.span(f)
        known = self._known.setdefault(f, {0: folder.offset})
        count, end = -(-folder.size // span), folder.offset + folder.packed - 1
        tried: set[int] = set()
        aims: dict[tuple[int, int], int] = {}
        ceiling, n, most = end, 0, span + (span >> 12)      # a block packs to no more than its length
        for _ in range(PROBES):
            if k in known:
                return known[k]
            low = max(j for j in known if j < k)
            above = [j for j in known if j > k]
            high, top = (min(above), known[min(above)]) if above else (count, end)
            if k - low == 1 and test is None and not self._marks.get(f):
                break           # nothing tells the block: it is counted from the one before it
            each = (top - known[low]) / (high - low)        # packed bytes of a block here, on average
            if k - low >= 3:
                # a block that is not told says nothing about which way to go: the first guess has to be near
                if (low, high) not in aims:
                    aims[low, high] = self._aim(f, low, k, top)
                each = (aims[low, high] - known[low]) / (k - low)
            back = (n + 1) // 2 + 0.5 if n % 2 else 0.5 - n // 2        # 0.5, 1.5, -0.5, 2.5, -1.5, ... blocks
            guess = int(known[low] + each * (k - low - back))
            # block k - 1 starts no earlier, and block k no later, than blocks of full length allow
            guess = min(max(guess, known[low] + 1, top - (high - k + 1) * most),
                        min(top, ceiling) - 1, known[low] + (k - low) * most)
            n += 1
            self.probes += 1
            at = next(self._resets(f, guess, top), None)
            if at is None:
                ceiling = guess             # no block starts between the guess and the known block above
                continue
            if at in tried:
                continue
            j = self._which(f, at, k, low, high, top, test, need)
            if j is None:
                tried.add(at)
            else:
                ceiling, n = end, 0
        if k in known:
            return known[k]
        low = max(j for j in known if j < k)
        if k - low > WALK:
            raise ValueError(f"{self.url}: block {k} of the 7z folder at byte {folder.offset} was not found in "
                             f"{PROBES} guesses, and the nearest block known before it is {low}: more than "
                             f"{WALK} blocks of {span} bytes to unpack on the way. The read can be asked again: "
                             "blocks found stay known for the job")
        for j in range(low, k):
            known[j + 1] = self._next(f, known[j])
        return known[k]

    def bytes(self, f: int, at: int, n: int, test: Callable[[_Block], bool] | None = None) -> bytes:
        """Bytes [at, at + n) of folder f's unpacked stream. `test`, where the place of the first block they
        lie in is not known, says whether a block is that one."""
        with _LOCK:
            folder = self.folders[f]
            if folder.plain and folder.coders[0][0] == COPY:
                return self.parts.read(folder.offset + at, n)
            span, out = self.span(f), []
            while n > 0:
                k, t = divmod(at, span)
                take = min(n, span - t)
                block = self._blocks.get((f, k))
                if block is None:
                    start = self._place(f, k, test, t + take)
                    block = self._blocks.get((f, k)) or _Block(self.parts, folder, self.url, start, span)
                    self._hold(f, k, block)
                self._blocks.move_to_end((f, k))
                try:
                    data = bytes(block.upto(t + take)[t:t + take])
                except lzma.LZMAError as e:
                    self._blocks.pop((f, k), None)
                    raise ValueError(f"{self.url}: the 7z folder at byte {folder.offset} does not unpack in its "
                                     f"block {k}: {e}") from e
                if len(data) != take:
                    raise ValueError(f"{self.url}: block {k} of the 7z folder at byte {folder.offset} ends "
                                     f"before byte {t + take} of it")
                out.append(data)
                at, n, test = at + take, n - take, None
            return b"".join(out)


class _MemberFile(stdio.RawIOBase):
    """A member's bytes as a seekable file: each read unpacks what it asks for."""

    def __init__(self, store: _Store, member: _Member):
        self._store, self._m, self._pos = store, member, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._m.size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._m.size if n is None or n < 0 else min(self._m.size, self._pos + n)
        if end <= self._pos:
            return b""
        data = self._store.bytes(self._m.folder, self._m.offset + self._pos, end - self._pos)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:       # noqa: ANN001 - any writable buffer, as RawIOBase takes
        view = memoryview(b).cast("B")
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


def _voxel_size(page: tifffile.TiffPage) -> dict[str, float] | None:
    """The pixel size the resolution tags state, where they state a scan's: a unit (inch or centimetre) and a
    pixel of at most MICRO nm. 72, 96 or 300 per inch is a print's size, not the specimen's: None."""
    unit = page.tags.get("ResolutionUnit")
    per = {2: 25_400_000.0, 3: 10_000_000.0}.get(int(unit.value) if unit is not None else 2)
    out: dict[str, float] = {}
    for axis, name in (("y", "YResolution"), ("x", "XResolution")):
        tag = page.tags.get(name)
        if per is None or tag is None:
            return None
        value = tag.value
        number = value[0] / value[1] if isinstance(value, tuple) and value[1] else 0.0
        if not number > 0 or per / number > MICRO:
            return None
        out[axis] = per / number
    return out


class _Slide:
    """The first image of one member: a page of JPEG (or otherwise compressed) tiles or strips."""

    def __init__(self, store: _Store, i: int):
        m = self._m = store.members[i]
        self._store, url, name = store, store.url, m.name
        folder = store.folders[m.folder]
        stored = folder.plain and folder.coders[0][0] == COPY
        span = 0 if stored else store.span(m.folder)
        head = store.bytes(m.folder, m.offset, min(16, m.size))
        said = _tiff_head(head, m.size)
        if said is None:
            raise ValueError(f"{url}: member {name!r} is not a TIFF this reader takes: its {m.size} bytes start "
                             f"with {head[:16]!r}")
        order, big, at = said
        if not stored:
            t = (m.offset + at) % span
            store.bytes(m.folder, m.offset + at, 2, lambda b: _ifd_like(bytes(b.upto(t + 1024)[t:t + 1024]),
                                                                        order, big))
        self._tif = tifffile.TiffFile(_MemberFile(store, m), name=name.rpartition("/")[2])
        page = self._page = self._tif.pages[0]      # the full-resolution image; no other IFD is read
        if not isinstance(page, tifffile.TiffPage):
            raise ValueError(f"{url}: the first IFD of member {name!r} is not an image")
        if page.axes not in ("YXS", "YX") or page.planarconfig != 1 or (page.is_tiled and page.tiledepth != 1):
            raise ValueError(f"{url}: the first image of member {name!r} has tifffile axes {page.axes!r} "
                             f"{tuple(page.shape)}, planar configuration {page.planarconfig}; this reader takes "
                             "one 2D image, grey or with its colour samples stored together")
        self._ny, self._nx = int(page.imagelength), int(page.imagewidth)
        self._th, self._tw = (int(page.tilelength), int(page.tilewidth)) if page.is_tiled \
            else (min(int(page.rowsperstrip), self._ny), self._nx)
        self._across, down = -(-self._nx // self._tw), -(-self._ny // self._th)
        self._offsets = np.asarray(page.dataoffsets, dtype=np.int64)
        self._counts = np.asarray(page.databytecounts, dtype=np.int64)
        if not len(self._offsets) == len(self._counts) == self._across * down:
            raise ValueError(f"{url}: member {name!r} has {len(self._offsets)} offsets and {len(self._counts)} "
                             f"byte counts for {down} x {self._across} tiles or strips of {self._th} x {self._tw}")
        if np.any(self._offsets + self._counts > m.size):
            raise ValueError(f"{url}: member {name!r} has tiles that end after its {m.size} bytes")
        self._samples = int(page.shape[2]) if page.axes == "YXS" else None
        self.axes = "yx" if self._samples is None else "cyx"
        self.shape: tuple[int, ...] = (self._ny, self._nx) if self._samples is None \
            else (self._samples, self._ny, self._nx)
        self.dtype = np.dtype(page.dtype)
        self.voxel_size_nm = _voxel_size(page)
        self.access = "chunk"
        self._tiles: OrderedDict[int, np.ndarray | None] = OrderedDict()
        self.jpeg = int(page.compression) == 7
        if self.jpeg and not stored:
            has = self._counts >= 4
            store.mark(m.folder, m.offset + self._offsets[has], m.offset + self._offsets[has] + self._counts[has])

    def _tile(self, index: int) -> np.ndarray | None:
        """Tile (or strip) `index` decoded, (rows, tw, samples) or (rows, tw); None for one of no bytes."""
        if index in self._tiles:
            self._tiles.move_to_end(index)
            return self._tiles[index]
        m, page, tile = self._m, self._page, None
        if self._counts[index] > 0:
            data = self._store.bytes(m.folder, m.offset + int(self._offsets[index]), int(self._counts[index]))
            if self.jpeg and data[:2] != b"\xff\xd8":
                raise ValueError(f"{self._store.url}: tile {index} of member {m.name!r} does not start as a "
                                 f"JPEG does ({data[:4]!r}): the bytes unpacked are not the ones its IFD names")
            decoded = page.decode(data, index, jpegtables=page.jpegtables, jpegheader=page.jpegheader,
                                  _fullsize=True)[0]
            if decoded is not None:
                tile = np.asarray(decoded).reshape((-1, self._tw) + self.shape[:-2])
                if tile.dtype != self.dtype:
                    raise ValueError(f"{self._store.url}: tile {index} of member {m.name!r} decodes to "
                                     f"{tile.dtype}, and its IFD says {self.dtype}")
        self._tiles[index] = tile
        while len(self._tiles) > TILES:
            self._tiles.popitem(last=False)
        return tile

    def read(self, region: Region) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region names the axes {sorted(region)}; the array's are {', '.join(self.axes)}")
        ysel, y0, y1 = _box(region.get("y", slice(None)), self._ny)
        xsel, x0, x1 = _box(region.get("x", slice(None)), self._nx)
        out = np.zeros((y1 - y0, x1 - x0) + self.shape[:-2], self.dtype)
        th, tw = self._th, self._tw
        tiles = [ty * self._across + tx for ty in range(y0 // th, -(-y1 // th)) for tx in range(x0 // tw, -(-x1 // tw))]
        with _LOCK:
            for index in sorted(tiles, key=lambda i: int(self._offsets[i])):      # in file order: blocks once
                tile = self._tile(index)
                if tile is None:            # a tile the file does not store stays 0, as tifffile fills it
                    continue
                top, left = index // self._across * th, index % self._across * tw
                ya, yb, xa, xb = max(y0, top), min(y1, top + tile.shape[0]), max(x0, left), min(x1, left + tw)
                out[ya - y0:yb - y0, xa - x0:xb - x0] = tile[ya - top:yb - top, xa - left:xb - left]
        out = out[ysel][:, xsel] if isinstance(ysel, slice) else out[ysel][xsel]
        if self._samples is None:
            return out
        return np.moveaxis(out, -1, 0)[region.get("c", slice(None))]


def _box(sel: int | slice, n: int) -> tuple[int | slice, int, int]:
    """A selection on an axis of n pixels as (the same selection inside the box, box start, box stop), the box
    being the pixels [start, stop) the selection lies in."""
    if not isinstance(sel, slice):
        k = range(n)[sel]           # IndexError when out of range, like numpy
        return 0, k, k + 1
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), 0, 0
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    stop = r[0] - lo + r.step * len(r)
    return slice(r[0] - lo, stop if stop >= 0 else None, r.step), lo, hi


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
        url, pattern, index = store.url, src.params.get("members"), src.params.get("index")
        if not isinstance(pattern, str) or not pattern:
            raise ValueError(f"{url}: `members` is needed, the name of one member or a glob over the names. The "
                             f"archive holds {len(store.members)} members: {_holds(store.members)}")
        chosen = sorted((i for i, m in enumerate(store.members) if fnmatchcase(m.name, pattern)),
                        key=lambda i: store.members[i].name)
        if not chosen:
            raise ValueError(f"{url}: `members` {pattern!r} matches none of the archive's {len(store.members)} "
                             f"members: {_holds(store.members)}")
        listed = "; ".join(f"{n}: {store.members[i].name!r} ({store.members[i].size} bytes)"
                           for n, i in enumerate(chosen[:SHOWN]))
        listed += f"; ... to {len(chosen) - 1}: {store.members[chosen[-1]].name!r}" if len(chosen) > SHOWN else ""
        if index is None and len(chosen) > 1:
            raise ValueError(f"{url}: `members` {pattern!r} matches {len(chosen)} members, and an array is one "
                             "slide (slides differ in height and width): name one member, or give `index`, the "
                             f"0-based place of one match in name order, and bind one raw per slide. {listed}")
        if index is not None and (isinstance(index, bool) or not isinstance(index, int)
                                  or not 0 <= index < len(chosen)):
            raise ValueError(f"{url}: `index` {index!r} is not one of the {len(chosen)} members that `members` "
                             f"{pattern!r} matches (0 to {len(chosen) - 1}). {listed}")
        i = chosen[index or 0]
        if i not in store.slides:
            store.slides[i] = _Slide(store, i)
        return store.slides[i]
