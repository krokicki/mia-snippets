"""8 bit RGB PNG images (colour type 2) of differing height and width, chosen by glob from the members of a 7z
archive, one image per z plane with its R, G and B samples as c (zcyx, uint8).

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled. Images of one size need no
canvas: the planes are then theirs.

A 7z archive packs its members into folders, each one compressed stream that can only be unpacked from its first
byte (a solid archive is one folder for everything), so no member can be had by range. The archive is staged whole
with `io.fetch` and its header is parsed here (the container, over the standard library's `lzma`). `open_array`
then unpacks the folders forward, as far as the last image its glob chooses, and reads each image's IHDR chunk,
so the heights and widths are known before any pixel is decoded. The stored bytes (the encoded PNGs) of every PNG
member passed are kept in memory, since a plane asked for later could otherwise only be had by unpacking its
folder again from the start. They are kept per archive, not per glob: the next array over the same archive (one
array per class folder of a solid archive, say) finds its images in memory or goes on from where the last open
stopped, so the arrays of one binding unpack an archive once between them.

A missing or too small canvas raises at open with the sizes of the whole array and the smallest canvas that holds
it, images larger than the canvas can be left out (`skip_larger`) and images that fit a smaller size left to
another array (`skip_fitting`). A PNG of another kind among the glob's (grey, palette, with alpha, 16 bit) raises
at open with the number of each kind. `read` decodes the files of the planes it is asked for, and none for a
region that lies on the fill.
"""
import lzma
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SQUARES = (32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
DECODED = 256 << 20         # bytes of decoded images an array keeps, the least recently read dropped first

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 30                  # bytes of an archive's PNG members (as stored: encoded) kept once unpacked
# property ids of the 7z header (7zFormat.txt)
(END, HEADER, ARCHIVE_PROPERTIES, ADDITIONAL_STREAMS, MAIN_STREAMS, FILES, PACK_INFO, UNPACK_INFO, SUBSTREAMS,
 SIZE, CRC, FOLDER, UNPACK_SIZES, STREAM_COUNTS, EMPTY_STREAM, EMPTY_FILE, ANTI, NAMES) = range(0x12)
ENCODED_HEADER = 0x17
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"      # the codec ids this reader unpacks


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


def _unpacked(fh: BinaryIO, folder: _Folder, url: str) -> Iterator[bytes]:
    """The folder's unpacked stream from its first byte, in pieces of at most PIECE bytes: `folder.size` bytes in
    all, and a packed stream that gives fewer raises."""
    decoder = _decoder(folder, url)
    at, packed, left = folder.offset, folder.packed, folder.size
    short = ValueError(f"{url}: the 7z folder at byte {folder.offset} ends before its {folder.size} unpacked bytes")
    while left:
        data = b""
        if decoder is None or decoder.needs_input:
            fh.seek(at)             # the place in the file is kept here, not left to the file object
            data = fh.read(min(PIECE, packed))
            at, packed = at + len(data), packed - len(data)
            if not data:
                raise short
        if decoder is None:
            out = data[:left]
        elif decoder.eof:
            raise short
        else:
            try:
                out = decoder.decompress(data, min(PIECE, left))
            except lzma.LZMAError as e:
                raise ValueError(f"{url}: the 7z folder at byte {folder.offset} does not unpack: {e}") from e
        left -= len(out)
        if out:
            yield out


def _archive(path: Path, url: str) -> tuple[list[_Folder], list[_Member]]:
    """The folders of a 7z archive and its members that have bytes (directories and empty files have none), in
    the archive's order."""
    with open(path, "rb") as fh:
        start = fh.read(START)
        if start[:6] != SIGNATURE:
            raise ValueError(f"{url}: not a 7z archive: header={start[:8]!r}")
        if len(start) < START or zlib.crc32(start[12:]) != struct.unpack("<I", start[8:12])[0]:
            raise ValueError(f"{url}: the 7z signature header fails its CRC")
        offset, size, crc = struct.unpack("<QQI", start[12:])
        if size > HEADER_MAX:
            raise ValueError(f"{url}: a 7z header of {size} bytes, more than the {HEADER_MAX} this reader takes")
        fh.seek(START + offset)
        header = fh.read(size)
        if len(header) != size or zlib.crc32(header) != crc:
            raise ValueError(f"{url}: the 7z header at byte {START + offset} is cut short or fails its CRC (an "
                             "archive in several volumes, or a damaged one)")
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
            if len(folders) != 1 or folders[0].size > HEADER_MAX:
                raise ValueError(f"{url}: a packed 7z header in {len(folders)} folders or of more than "
                                 f"{HEADER_MAX} bytes")
            header = b"".join(_unpacked(fh, folders[0], url))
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
    places = [(f, at, size, crc) for f, sub in enumerate(streams)
              for at, (size, crc) in zip(_starts([s for s, _ in sub]), sub)]
    if len(filled) != len(places):
        raise ValueError(f"{url}: the 7z header lists {len(filled)} files with bytes and {len(places)} streams")
    return folders, [_Member(name, *place) for name, place in zip(filled, places)]


def _starts(sizes: list[int]) -> list[int]:
    out, at = [], 0
    for size in sizes:
        out.append(at)
        at += size
    return out


class _Pass:
    """One pass over a folder's unpacked stream, from its first byte forward."""

    def __init__(self, path: Path, folder: _Folder, url: str):
        self._fh = open(path, "rb")
        self._pieces, self._piece, self._url = _unpacked(self._fh, folder, url), b"", url
        self.at = 0                 # how many of the folder's members here have been passed
        self._pos = 0               # the stream offset the next byte handed out has

    def take(self, offset: int, size: int) -> bytes:
        """The `size` bytes at `offset` of the stream, which must not lie before what was handed out."""
        skip, parts = offset - self._pos, []
        while skip or size:
            if not self._piece:
                self._piece = next(self._pieces, b"")
                if not self._piece:
                    raise ValueError(f"{self._url}: the 7z folder ends before byte {offset + size} of its stream")
            if skip:
                drop = min(skip, len(self._piece))
                self._piece, skip = self._piece[drop:], skip - drop
            else:
                parts.append(self._piece[:size])
                self._piece, size = self._piece[len(parts[-1]):], size - len(parts[-1])
        data = b"".join(parts)
        self._pos = offset + len(data)
        return data

    def close(self) -> None:
        self._pieces.close()
        self._fh.close()


class _NotPng(ValueError):
    """A member that a glob chooses does not start with the PNG signature."""


class _Unpacker:
    """The stored bytes of an archive's PNG members, for every array over the archive. A folder is unpacked forward
    from where the last read left it, and the PNG members passed on the way are kept, whichever glob chooses them
    (KEEP bytes at most: members no array has chosen yet are dropped first, then the oldest), so a member behind
    that place comes from memory; only one that was dropped starts the folder again. A member that is not a PNG
    is passed without being held."""

    def __init__(self, path: Path, url: str, folders: list[_Folder], members: list[_Member]):
        self._path, self._url, self._folders, self._members = path, url, folders, members
        self._order: dict[int, list[int]] = {}      # folder -> its members, in stream order
        self._rank: dict[int, int] = {}             # member -> its place in that order
        for k in sorted(range(len(members)), key=lambda k: members[k].offset):
            order = self._order.setdefault(members[k].folder, [])
            self._rank[k] = len(order)
            order.append(k)
        self._passes: dict[int, _Pass] = {}
        self._chosen: set[int] = set()              # the members an array has chosen
        self._kept: dict[int, bytes] = {}           # chosen members passed, oldest first
        self._spare: dict[int, bytes] = {}          # PNG members passed that no array has chosen yet
        self._held = 0
        self._refused: dict[int, tuple[type[ValueError], str]] = {}     # members passed that cannot be read

    def choose(self, ks: Iterable[int]) -> None:
        """The members an array reads: what is kept of them is dropped last."""
        for k in ks:
            self._chosen.add(k)
            if k in self._spare:
                self._kept[k] = self._spare.pop(k)

    def data(self, k: int) -> bytes:
        """Member k's bytes as the archive stores them, checked against its CRC32. Raises for a member that is
        not a PNG."""
        if k in self._kept:
            return self._kept[k]
        folder = self._members[k].folder
        order, run = self._order[folder], self._passes.get(folder)
        while k not in self._refused:
            if run is None or run.at > self._rank[k]:
                if run is not None:
                    run.close()
                run = self._passes[folder] = _Pass(self._path, self._folders[folder], self._url)
            j = order[run.at]
            member = self._members[j]
            name = f"{self._url}::{member.name}"
            try:
                data = run.take(member.offset, min(len(PNG), member.size))
                if data == PNG:
                    data += run.take(member.offset + len(PNG), member.size - len(PNG))
            except BaseException:           # a pass that failed is at no known place: the next read starts anew
                run.close()
                del self._passes[folder]
                raise
            run.at += 1
            if run.at == len(order):        # nothing lies further in: the file can go
                run.close()
            if data[:len(PNG)] != PNG:
                # the rest of the member is passed over, unheld, when the next one is taken
                self._refused[j] = (_NotPng, f"{name} is not a PNG (starts {data!r})")
            elif member.crc is not None and zlib.crc32(data) != member.crc:
                self._refused[j] = (ValueError, f"{name}: the unpacked member fails the archive's CRC32")
            else:
                if len(data) <= KEEP:
                    self._keep(j, data)
                if j == k:
                    return data
        kind, why = self._refused[k]
        raise kind(why)

    def _keep(self, j: int, data: bytes) -> None:
        if j in self._kept or j in self._spare:      # passed again, on the way to one that was dropped
            return
        (self._kept if j in self._chosen else self._spare)[j] = data
        self._held += len(data)
        while self._held > KEEP:
            drop = self._spare or self._kept
            self._held -= len(drop.pop(next(iter(drop))))


def _folders(names: list[str]) -> str:
    """What an archive offers a glob, for an error message: its folders with the number of files in each and the
    first of them. Where there are more than LISTED, the deepest folders are counted into their parents until the
    list is that short."""
    count: dict[tuple[str, ...], tuple[int, str]] = {}      # folder -> (files, the first of them by name)
    for n in sorted(names):
        folder = tuple(n.split("/")[:-1])
        count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n)
    merged: set[tuple[str, ...]] = set()
    while len(count) > LISTED and max(map(len, count)) > 1:
        depth = max(map(len, count))
        for folder in sorted(f for f in count if len(f) == depth):
            n, first = count.pop(folder)
            up = count.get(folder[:-1], (0, first))
            count[folder[:-1]] = (up[0] + n, min(up[1], first))
            merged.add(folder[:-1])
    shown = [f"{'/'.join(f) + '/' if f else '(top level)'} ({n} files{', subfolders included' * (f in merged)}, "
             f"e.g. {first})" for f, (n, first) in sorted(count.items())]
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _header(data: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the IHDR chunk of a file that starts with the PNG signature
    (8 bytes): chunk length (4), 'IHDR', width (4), height (4), bit depth, colour type, compression, filter and
    interlace methods (1 each), CRC32 (4). Nothing is decoded."""
    if len(data) < 33 or data[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{name}: a PNG of {len(data)} bytes whose first chunk is not a 13 byte IHDR")
    if zlib.crc32(data[12:29]) != int.from_bytes(data[29:33], "big"):
        raise ValueError(f"{name}: the PNG's IHDR chunk fails its CRC32")
    w, h, bits, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if not h or not w or compression or filtering or interlace > 1:
        raise ValueError(f"{name}: the PNG's IHDR gives {h}x{w} (height x width), compression method "
                         f"{compression}, filter method {filtering}, interlace method {interlace}; PNG defines "
                         "sizes above 0, methods 0 and interlace 0 or 1")
    return h, w, bits, colour


class _Images:
    """The images a glob chooses in one archive, sorted by name: the IHDR of each, read as their folders are
    unpacked, and their stored bytes."""

    def __init__(self, unpacker: _Unpacker, url: str, folders: list[_Folder], members: list[_Member],
                 chosen: list[int]):
        self.url, self.names = url, [members[k].name for k in chosen]
        self._unpacker, self._chosen = unpacker, chosen
        for folder in sorted({members[k].folder for k in chosen}):
            _decoder(folders[folder], url)      # a folder this reader cannot unpack is refused before the pass
        unpacker.choose(chosen)
        headers: dict[int, tuple[int, int, int, int]] = {}
        for k in sorted(chosen, key=lambda k: (members[k].folder, members[k].offset)):
            headers[k] = _header(unpacker.data(k), f"{url}::{members[k].name}")
        kinds = Counter(headers[k][2:] for k in chosen)
        if set(kinds) != {(8, 2)}:
            first = {headers[k][2:]: members[k].name for k in reversed(chosen)}     # the first of each kind
            raise ValueError(
                f"the {len(chosen)} PNGs of {url} that the glob matches are " + ", ".join(
                    f"{n} {KINDS.get(colour, 'unknown')} of {bits} bits (colour type {colour}, e.g. "
                    f"{first[bits, colour]})" for (bits, colour), n in sorted(kinds.items()))
                + "; this snippet reads RGB PNGs of 8 bits (colour type 2) only: give a glob that matches no others")
        self.sizes = [headers[k][:2] for k in chosen]       # (height, width) of each

    def data(self, i: int) -> bytes:
        """Image i's bytes as the archive stores them: from memory, or by unpacking its folder again when the
        archive's PNGs pass KEEP bytes and this one was dropped."""
        return self._unpacker.data(self._chosen[i])


# One process opens the arrays of one binding. What open reads of an archive is kept here, by the staged file: its
# header and its unpacker for every array over it, and the images of each glob.
_ARCHIVES: dict[tuple[str, int, int], tuple[list[_Folder], list[_Member], _Unpacker]] = {}
_IMAGES: dict[tuple[str, int, int, str], _Images] = {}


def _images(path: Path, url: str, glob: str | None) -> _Images:
    """The images of the archive staged at `path` that the glob chooses; raises with the archive's folders when
    there is no glob or it matches nothing."""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _ARCHIVES:
        folders, members = _archive(path, url)
        _ARCHIVES[key] = (folders, members, _Unpacker(path, url, folders, members))
    folders, members, unpacker = _ARCHIVES[key]
    names = [m.name for m in members]
    if glob is None:
        raise ValueError("params.members is required: the member name pattern of the images, such as "
                         f"'images/*/*.png'; {url} has {_folders(names) or 'no members with bytes'}")
    if (*key, glob) not in _IMAGES:
        # fnmatch syntax, case-sensitive, `*` also crosses `/`
        chosen = sorted((k for k, n in enumerate(names) if fnmatchcase(n, glob)), key=lambda k: names[k])
        if not chosen:
            raise ValueError(f"no member of {url} matches params.members {glob!r}; the archive has "
                             f"{_folders(names) or 'no members with bytes'}")
        if len({names[k] for k in chosen}) != len(chosen):
            raise ValueError(f"{url}: params.members {glob!r} matches two members of one name")
        try:
            _IMAGES[(*key, glob)] = _Images(unpacker, url, folders, members, chosen)
        except _NotPng as e:
            raise ValueError(f"{e}; params.members {glob!r} must match PNG images only. The archive has "
                             f"{_folders(names)}") from e
    return _IMAGES[(*key, glob)]


Found = tuple[_Images, int, int, int]       # (the archive's images, the image's index there, height, width)


def _name(f: Found) -> str:
    return f"{f[0].url}::{f[0].names[f[1]]}"


def _sizes(found: list[Found]) -> str:
    """What the images offer a canvas: the range of their heights and widths, the most common size, how many fit
    each square, and the smallest canvas that holds them all."""
    hs, ws = [f[2] for f in found], [f[3] for f in found]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    (ch, cw), common = Counter(zip(hs, ws)).most_common(1)[0]
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    return (f"the {len(found)} images are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width; {common} are {ch}x{cw}, the most common size; {', '.join(fits)}); the tallest is "
            f"{found[kh][0].names[found[kh][1]]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{found[kw][0].names[found[kw][1]]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is "
            f"canvas: [{hs[kh]}, {ws[kw]}]")


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`, its R, G and B samples along c. A file is
    decoded when a region that meets it is read; the decoded images last read are kept (DECODED bytes), so the
    channels and patches of one image, asked for one after another, cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a PNG's pHYs chunk, where there is one, is a print density, not a pixel size

    def __init__(self, planes: list[Found], canvas: tuple[int, int], fill: int):
        self._planes, self._canvas, self._fill = planes, canvas, fill
        self.shape = (len(planes), 3, *canvas)
        self._decoded: dict[int, np.ndarray] = {}       # plane -> its image (h, w, 3), the last read last
        self._bytes = 0

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"region names the axes {unknown}; the array's axes are {self.axes}")
        # the planes, channels, canvas rows and canvas columns asked for; an index out of range raises, like numpy
        asked = [np.arange(n)[region.get(axis, slice(None))] for axis, n in zip(self.axes, self.shape)]
        planes, channels, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.full((len(planes), len(channels), len(rows), len(cols)), self._fill, self.dtype)
        H, W = self._canvas
        for n, k in enumerate(planes):
            h, w = self._planes[k][2:]
            top, left = (H - h) // 2, (W - w) // 2
            on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
            if len(channels) and on_y.any() and on_x.any():     # the region meets file k: its pixels there
                image = self._image(int(k))[np.ix_(rows[on_y] - top, cols[on_x] - left, channels)]
                out[n][np.ix_(np.arange(len(channels)), on_y, on_x)] = image.transpose(2, 0, 1)
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 3): the PNG's R, G and B samples as stored."""
        a = self._decoded.pop(k, None)
        if a is None:
            images, i, h, w = self._planes[k]
            name = _name(self._planes[k])
            try:
                a = np.asarray(imagecodecs.png_decode(images.data(i)))      # the bytes passed the archive's CRC32
            except imagecodecs.PngError as e:
                raise ValueError(f"{name}: the PNG does not decode: {e}") from e
            if a.shape == (h, w, 4):
                # a tRNS chunk names one colour as transparent; the decoder states it as a fourth sample, and the
                # three stored ones are unchanged before it
                a = a[..., :3]
            if a.dtype != self.dtype or a.shape != (h, w, 3):
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its IHDR gives {h}x{w} (height x "
                                 "width) with three samples of 8 bits")
            a = np.ascontiguousarray(a)
            self._bytes += a.nbytes
        self._decoded[k] = a
        while self._bytes > DECODED and len(self._decoded) > 1:
            self._bytes -= self._decoded.pop(next(iter(self._decoded))).nbytes
        return a


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, fill, count = p.get("members"), p.get("canvas"), p.get("fill", 0), p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.members must be a member name pattern such as 'images/*/*.png', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if skip_larger and canvas is None:
        raise ValueError("params.skip_larger leaves out the images larger than params.canvas, which is not given")
    urls = list(src.urls)
    if not urls:
        raise ValueError("urls must name a 7z archive")
    for url in urls:
        if "::" in url.split("://", 1)[-1].partition("/")[2]:
            raise ValueError(f"{url}: a url is the plain url of a 7z archive, and the pattern for the images inside "
                             "it goes in params.members (<url>::<member> is a zip member's address, which the "
                             "harness would look up in a zip directory)")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls name the same archive twice")

    found: list[Found] = []
    for url in urls:            # no member of a 7z folder can be had by range: the whole archive, staged once
        images = _images(io.fetch(url), url, glob)
        found += [(images, i, h, w) for i, (h, w) in enumerate(images.sizes)]

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in found if f[2] > skip_fitting[0] or f[3] > skip_fitting[1]]
        left = (f"; of the {len(found)} images the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    if canvas is None:
        if len({f[2:] for f in rest}) > 1:
            raise ValueError("params.canvas is required, [height, width] of every plane, since the images differ "
                             f"in size: {_sizes(rest)}{left}. Images larger than the canvas raise, or are left "
                             "out with skip_larger: true")
        canvas = list(rest[0][2:])      # images of one size: the planes are theirs
    H, W = canvas
    larger = [f for f in rest if f[2] > H or f[3] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{_name(larger[0])} ({larger[0][2]}x{larger[0][3]}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         "array")
    chosen = [f for f in rest if f[2] <= H and f[3] <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.members and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches)")
    return _Canvas(chosen, (H, W), fill)
