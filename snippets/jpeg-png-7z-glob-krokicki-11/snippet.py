"""One image per member (JPEG or palette PNG, told apart by the member's first bytes) of a 7z archive, the
members chosen by a glob over their names and stacked along z. A colour JPEG's samples are a `c` axis (`zcyx`);
a palette PNG is one `uint8` plane of its stored indices or of its palette greys, as `palette` says.

Planes are in name order unless `pair_members` is given: then plane k is the member whose stem, less
`pair_suffix`, is the stem of the k-th member (by name) that `pair_members` matches in the same archive, and
open fails unless the two sets of stems match one to one.

A 7z archive packs its members into folders, each one compressed stream that can only be unpacked from its
first byte (a solid archive is one folder for everything), so no member can be had by range. The archive is
staged whole with `io.fetch`, its header is parsed here (the container, over the standard library's `lzma`),
and `read` unpacks a folder forward to the member it is asked for. Each array keeps its place in the stream
and the members of its own it has passed, so a folder is unpacked once per array however the planes are asked
for, as long as the array's members fit in KEEP bytes.
"""
import lzma
import struct
import zlib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Iterator, NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

MODES = ("index", "grey")
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PALETTE = 3                     # IHDR colour type: each sample is an index into the PLTE chunk
GREY = 0                        # IHDR colour type: one sample per pixel
DEPTHS = (1, 2, 4, 8)           # the bit depths a palette PNG may have

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 30                  # bytes of an array's members (as stored: encoded images) kept once unpacked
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


class _Unpacker:
    """The stored bytes of an array's members. A folder is unpacked forward from where the last read left it,
    and the array's members passed on the way are kept (KEEP bytes at most, the oldest dropped first), so a
    member behind that place comes from memory; only one that was dropped starts the folder again."""

    def __init__(self, path: Path, url: str, folders: list[_Folder], members: list[_Member]):
        self._path, self._url, self._folders, self._members = path, url, folders, members
        self._order: dict[int, list[int]] = {}      # folder -> its members here, in stream order
        self._rank: dict[int, int] = {}             # member -> its place in that order
        for k in sorted(range(len(members)), key=lambda k: members[k].offset):
            order = self._order.setdefault(members[k].folder, [])
            self._rank[k] = len(order)
            order.append(k)
        self._passes: dict[int, _Pass] = {}
        self._kept: dict[int, bytes] = {}
        self._held = 0

    def data(self, k: int) -> bytes:
        """Member k's bytes as the archive stores them, checked against its CRC32."""
        if k in self._kept:
            return self._kept[k]
        folder = self._members[k].folder
        order, run = self._order[folder], self._passes.get(folder)
        if run is None or run.at > self._rank[k]:
            if run is not None:
                run.close()
            run = self._passes[folder] = _Pass(self._path, self._folders[folder], self._url)
        while True:
            j = order[run.at]
            member = self._members[j]
            data = run.take(member.offset, member.size)
            run.at += 1
            if member.crc is not None and zlib.crc32(data) != member.crc:
                raise ValueError(f"{self._url}::{member.name}: the unpacked member fails the archive's CRC32")
            if run.at == len(order):        # nothing of this array lies further in: the file can go
                run.close()
            if len(data) <= KEEP:
                self._kept[j] = data
                self._held += len(data)
                while self._held > KEEP:
                    self._held -= len(self._kept.pop(next(iter(self._kept))))
            if j == k:
                return data


def _chunks(data: bytes, url: str) -> list[tuple[bytes, bytes, bytes]]:
    """The PNG's chunks up to IEND as (type, body, the whole chunk with length and CRC)."""
    out, pos = [], len(PNG)
    while pos + 12 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + n
        if end > len(data):
            break
        out.append((kind, data[pos + 8:pos + 8 + n], data[pos:end]))
        if kind == b"IEND":
            return out
        pos = end
    raise ValueError(f"{url}: a truncated PNG (no IEND chunk)")


def _palette_png(data: bytes, url: str, mode: str | None) -> np.ndarray:
    """A palette PNG as (Y, X) uint8: its stored indices, or the grey value of each index's palette colour."""
    chunks = _chunks(data, url)
    if not chunks or chunks[0][0] != b"IHDR" or len(chunks[0][1]) != 13:
        raise ValueError(f"{url}: a PNG without an IHDR chunk first")
    width, height, depth, colour = struct.unpack(">IIBB", chunks[0][1][:10])
    if colour != PALETTE or depth not in DEPTHS:
        raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}; this snippet reads palette "
                         "(colour type 3) PNGs only, not grey or colour PNGs")
    if mode is None:
        raise ValueError(f"{url}: a palette PNG; params.palette must say which value a pixel gets, one of "
                         f"{MODES} (the stored index, or the palette colour as one grey value)")
    # The same IDAT stream under a greyscale header: libpng undoes the filters and the interlacing and returns
    # the samples, which are the indices. Every other chunk (PLTE, tRNS, bKGD, ...) is left out.
    ihdr = b"IHDR" + chunks[0][1][:9] + bytes([GREY]) + chunks[0][1][10:]
    grey = b"".join([PNG, struct.pack(">I", 13), ihdr, struct.pack(">I", zlib.crc32(ihdr)),
                     *(whole for kind, _, whole in chunks if kind in (b"IDAT", b"IEND"))])
    idx = np.asarray(imagecodecs.png_decode(grey))
    if idx.shape != (height, width) or idx.dtype != np.uint8:
        raise ValueError(f"{url}: indices decoded as {idx.dtype} {idx.shape}, the header says uint8 "
                         f"{(height, width)}")
    step = 255 // ((1 << depth) - 1)        # libpng spreads 1/2/4-bit grey over 0..255: 2-bit 0..3 is 0,85,170,255
    if step > 1:
        if (idx % step).any():
            raise ValueError(f"{url}: {depth}-bit samples decoded to values that are not multiples of {step}")
        idx = idx // step
    if mode == "index":
        return idx
    plte = [body for kind, body, _ in chunks if kind == b"PLTE"]
    if len(plte) != 1 or not plte[0] or len(plte[0]) % 3:
        raise ValueError(f"{url}: a palette PNG without one valid PLTE chunk")
    colours = np.frombuffer(plte[0], np.uint8).reshape(-1, 3)
    used = np.flatnonzero(np.bincount(idx.ravel(), minlength=256))
    if used[-1] >= len(colours):
        raise ValueError(f"{url}: pixel index {int(used[-1])} is outside the {len(colours)}-colour palette")
    for i in used:
        r, g, b = (int(v) for v in colours[i])
        if not r == g == b:
            raise ValueError(f"{url}: palette index {int(i)} is the colour ({r}, {g}, {b}), not a grey, so its "
                             "pixels have no grey value; use palette: index for the stored indices")
    alpha = b"".join(body for kind, body, _ in chunks if kind == b"tRNS")
    clear = [int(i) for i in used if i < len(alpha) and alpha[i] != 255]
    if clear:
        raise ValueError(f"{url}: palette indices {clear[:8]} are transparent (tRNS chunk), so their pixels "
                         "have no single grey value; use palette: index for the stored indices")
    lut = np.zeros(256, np.uint8)
    lut[:len(colours)] = colours[:, 0]
    return lut[idx]


def _decode(data: bytes, url: str, mode: str | None) -> np.ndarray:
    """The member's one image as (Y, X) or (C, Y, X), by its magic bytes (a member's name is not trusted)."""
    if data[:8] == PNG:
        return _palette_png(data, url, mode)
    if data[:3] != JPEG:
        raise ValueError(f"{url}: not a JPEG or PNG file: header={data[:8]!r}")
    if mode is not None:
        raise ValueError(f"{url}: a JPEG; params.palette is for palette PNG files, drop it")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim == 3:
        a = np.ascontiguousarray(np.moveaxis(a, 2, 0))      # (Y, X, S) -> (C, Y, X), c in the file's sample order
    if a.ndim not in (2, 3):
        raise ValueError(f"{url}: decoded to shape {a.shape}, not (Y, X) or (Y, X, S)")
    return a


class _Tiles:
    def __init__(self, unpacker: _Unpacker, names: list[str], mode: str | None):
        self._unpacker, self._names, self._mode = unpacker, names, mode
        first = self._load(0)                               # (Y, X) or (C, Y, X); every member must match
        self._plane_shape, self.dtype = first.shape, np.dtype(first.dtype)
        self.axes = ("z" if len(names) > 1 else "") + ("cyx" if first.ndim == 3 else "yx")
        self.shape: tuple[int, ...] = ((len(names),) if len(names) > 1 else ()) + first.shape
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # JFIF density and pHYs describe print size, not the pixel size
        self._last: tuple[int, np.ndarray] = (0, first)     # the last member decoded: c planes are read one by one

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in self.axes if k != "z")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._names))[sel])[idx]   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Member k as (Y, X) or (C, Y, X), checked against member 0."""
        if self._last[0] == k:
            return self._last[1]
        a = self._load(k)
        if a.shape != self._plane_shape or a.dtype != self.dtype:
            raise ValueError(f"{self._names[k]}: {a.dtype} {a.shape} differs from the first member's "
                             f"{self.dtype} {self._plane_shape}; all members of one array must agree")
        self._last = (k, a)
        return a

    def _load(self, k: int) -> np.ndarray:
        return _decode(self._unpacker.data(k), self._names[k], self._mode)


def _matching(members: list[_Member], pattern: str, url: str, what: str) -> list[_Member]:
    """The members whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`),
    sorted by name."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{what} must be a glob over the archive's member names, got {pattern!r}")
    found = sorted((m for m in members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
    if not found:
        raise ValueError(f"no member of {url} matches params.{what} {pattern!r} (the archive has {len(members)} "
                         f"members with bytes, the first {[m.name for m in members[:3]]})")
    if len({m.name for m in found}) != len(found):
        raise ValueError(f"{url}: params.{what} {pattern!r} matches two members of one name")
    return found


def _stem(name: str) -> str:
    """The member's name without its directories and its last extension."""
    name = name.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _by_stem(members: list[_Member], suffix: str, what: str) -> dict[str, _Member]:
    """stem (less `suffix`, which every stem must end with) -> member; two members with one stem raise."""
    out: dict[str, _Member] = {}
    for m in members:
        stem = _stem(m.name)
        if not stem.endswith(suffix):
            raise ValueError(f"{m.name}: the member's stem does not end with params.pair_suffix {suffix!r}")
        key = stem[:len(stem) - len(suffix)]
        if key in out:
            raise ValueError(f"params.{what}: {out[key].name} and {m.name} have the same stem {key!r}, so stems "
                             "do not pair members one to one")
        out[key] = m
    return out


def _paired(members: list[_Member], others: list[_Member], suffix: str) -> list[_Member]:
    """`members` in the order of `others`: the one whose stem less `suffix` is the stem of others[k], for each k."""
    mine, theirs = _by_stem(members, suffix, "members"), _by_stem(others, "", "pair_members")
    missing = [k for k in theirs if k not in mine]
    extra = [k for k in mine if k not in theirs]
    if missing or extra:
        raise ValueError(f"the stems of params.members (less {suffix!r}) and of params.pair_members do not pair "
                         f"one to one: {len(missing)} of pair_members have no member here (first {missing[:3]}), "
                         f"{len(extra)} members here have none in pair_members (first {extra[:3]})")
    return [mine[k] for k in theirs]


def open_array(src: Source, io: IO) -> Array:
    mode, pair, suffix = (src.params.get(k) for k in ("palette", "pair_members", "pair_suffix"))
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.palette must be one of {MODES}, got {mode!r}")
    if suffix is not None and (not isinstance(suffix, str) or pair is None):
        raise ValueError("params.pair_suffix must be a string and needs params.pair_members")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"urls must be the one plain url of a 7z archive, its members named by params.members "
                         f"(not <url>::<member>, which is a zip member's address), got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range: the whole archive, staged once
    folders, members = _archive(path, url)
    chosen = _matching(members, src.params.get("members"), url, "members")
    if pair is not None:
        chosen = _paired(chosen, _matching(members, pair, url, "pair_members"), suffix or "")
    for folder in sorted({m.folder for m in chosen}):
        _decoder(folders[folder], url)      # a folder this reader cannot unpack is refused here, not at a read
    return _Tiles(_Unpacker(path, url, folders, chosen), [f"{url}::{m.name}" for m in chosen], mode)
