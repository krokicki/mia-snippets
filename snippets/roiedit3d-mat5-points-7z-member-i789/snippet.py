"""A label only: the nucleus positions of a RoiEdit3D result (`<image>_MODK*_edited*.mat`, a MATLAB v5 MAT-file
that is a member of a 7z archive), marked on the grid of the TIFF stack it belongs to, another member of the same
archive, as `zyx` instance ids.

`urls` is the one plain url of the 7z archive. No member of a 7z folder can be had by range, so the archive is
staged whole with `io.fetch` (the paired raw stages the same file) and its header is parsed here, over the standard
library's `lzma`. `params.members` names the MAT-file; the TIFF is `<imname><imext>` beside it, the image the file
names, or the member `params.image` names. Only the TIFF's header is read, never a page.

The MAT-file is parsed here too (level 5 format: a 128-byte header, then one element per variable, each usually
zlib-compressed). It holds the tool's table as a cell array, the names of its columns, and how the tool turned
the stack before it showed it:

    data_edited     N x C cells, one row per nucleus: logicals, numbers, texts and Java strings mixed
    columnNames     1 x C cells of text: 'Check' 'uniqueID' 'Name' ... 'xc' 'yc' 'zc' 'S_11' ...
    imname, imext   the image's name and extension, '181126_4023_agar_007' and '.tif'
    flagAlign, cum2 the slices were shifted in the plane: cum2 is 2 x slices, the x and the y shift of each
    flagRotateX     the stack was turned 180 degrees about x (y and z reversed); flagRotateY about y (x and z)
    rotation        radians: the stack was turned by this angle about x, in micrometres (`scaling`)
    scaling         [x y z] micrometres per voxel, as the tool was told

The columns xc, yc, zc are positions in the stack as the tool showed it, counted from 1 (the centre of the first
voxel is 1), x along the columns, y along the rows and z along the slices. With `grid: acquired` (the default)
the tool's steps are undone in reverse order, so that a row lies on the stack as acquired, the TIFF:

    1. rotation r:  u = y - (ny + 1) / 2,  v = (z - (nz + 1) / 2) * scaling_z / scaling_y
                    y = u cos r + v sin r + (ny + 1) / 2,  z = (v cos r - u sin r) * scaling_y / scaling_z + (nz + 1) / 2
    2. flagRotateX: y = ny + 1 - y, z = nz + 1 - z;   flagRotateY: x = nx + 1 - x, z = nz + 1 - z
    3. flagAlign:   x = x - cum2[0, k], y = y - cum2[1, k], k the slice the row now lies in
    index = floor(coordinate - 0.5)         per axis, 0-based

With `grid: displayed` the positions are taken as they stand (for a TIFF that is the image as the tool showed it).

A marked voxel holds the row's number in the table, from 1 as MATLAB numbers rows; every other voxel is 0. Of
several rows that fall in one voxel the lowest row number is painted, and a row outside the grid is left out.
With `radius`, every voxel within that many voxels of a row's voxel is marked too. `read` paints only the region
it is asked for.
"""
import io as stdio
import lzma
import math
import struct
import zlib
from bisect import bisect_right
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "roiedit3d-mat5-points-7z-member-i789"
# ---- the 7z archive ----
SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 24                  # unpacked bytes behind its place that a stream keeps
SHOWN = 20                      # member names quoted in an error
# property ids of the 7z header (7zFormat.txt)
(END, HEADER, ARCHIVE_PROPERTIES, ADDITIONAL_STREAMS, MAIN_STREAMS, FILES, PACK_INFO, UNPACK_INFO, SUBSTREAMS,
 SIZE, CRC, FOLDER, UNPACK_SIZES, STREAM_COUNTS, EMPTY_STREAM, EMPTY_FILE, ANTI, NAMES) = range(0x12)
ENCODED_HEADER = 0x17
COPY, LZMA1, LZMA2 = b"\x00", b"\x03\x01\x01", b"\x21"      # the codec ids this reader unpacks
# ---- the MAT-file ----
TABLE, COLUMNS, IMAGE, EXTENSION, SCALING, FRAME = "data_edited", "columnNames", "imname", "imext", "scaling", "frame"
POSITION = ("xc", "yc", "zc")       # the table's columns of a row's position: along columns, rows, slices
ALIGN, SHIFTS, TURN_X, TURN_Y, ANGLE = "flagAlign", "cum2", "flagRotateX", "flagRotateY", "rotation"
UNREAD = ("flagRotateZ", "flagMirror", "flagInterpZ")       # steps of the tool not seen set in any file read
MAGIC = b"MATLAB 5.0 MAT-file"
MAT_HEADER = 128                    # descriptive text, subsystem offset, version, then the endian indicator
MAT_MAX = 256 * 2**20               # a MAT-file member longer than this is not a table of positions
MI_INT8, MI_INT32, MI_UINT32, MI_UTF8, MI_MATRIX, MI_COMPRESSED = 1, 5, 6, 16, 14, 15
STORED = {1: "i1", 2: "u1", 3: "<i2", 4: "<u2", 5: "<i4", 6: "<u4", 7: "<f4", 9: "<f8", 12: "<i8", 13: "<u8",
          16: "u1", 17: "<u2", 18: "<u4"}
CLASSES = {1: "cell", 2: "struct", 3: "object", 4: "char", 5: "sparse", 6: "double", 7: "single", 8: "int8",
           9: "uint8", 10: "int16", 11: "uint16", 12: "int32", 13: "uint32", 14: "int64", 15: "uint64",
           16: "function handle", 17: "opaque"}
CELL, CHAR, OPAQUE = 1, 4, 17
NUMERIC = range(6, 16)
LOGICAL, COMPLEX = 0x02, 0x08       # bits of the array flags' second byte
HEAD = 4096                         # bytes of a variable inflated to learn its name, class and dimensions
TABLE_MAX = 256 * 2**20             # a table that inflates to more than this is not a table of positions
# ---- the label ----
GRIDS = ("acquired", "displayed")
RADIUS_MAX = 16
ID_MAX = 2**32 - 1
OUTSIDE_MAX = 0.05                  # the share of a table's rows that may lie outside the grid and be left out
LISTED = 40
TIFF = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
TIFF_AXIS = {"Z": "z", "Q": "z", "I": "z", "C": "c", "S": "c", "Y": "y", "X": "x"}      # tifffile letter -> czyx
# ImageJ's unit names (the description's `unit=`) in nm; micron also as written with a micro sign or a backslash u
UNITS = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
         "\\u00B5m": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9, "inch": 2.54e7}
Index = int | slice
Buffer = bytes | memoryview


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


def _restarts(path: Path, folder: _Folder, url: str, upto: int) -> list[tuple[int, int]]:
    """(offset in the folder's unpacked stream, offset in the archive file) of every place a decoder can start
    from to reach a byte before `upto`, in order; empty for a stored (Copy) folder, which is read in place.

    LZMA has one, the folder's first byte. An LZMA2 stream is a row of chunks, each with a header that gives
    its unpacked and packed sizes and says whether it starts with an empty dictionary: a chunk that does needs
    nothing before it. The headers are walked (6 bytes read per chunk, nothing unpacked)."""
    if _decoder(folder, url) is None:
        return []
    if folder.coders[0][0] != LZMA2:
        return [(0, folder.offset)]
    out, pos, at, end = [], 0, folder.offset, folder.offset + folder.packed
    with open(path, "rb", buffering=0) as fh:
        while pos < upto and at < end:
            fh.seek(at)
            head = fh.read(6).ljust(6, b"\0")
            control = head[0]
            if control == 0:            # the end of the stream
                break
            if control < 0x80:          # a stored chunk; 1 empties the dictionary first, 2 does not
                if control > 2:
                    raise ValueError(f"{url}: LZMA2 chunk control byte 0x{control:02x} at byte {at}")
                size, reset = int.from_bytes(head[1:3], "big") + 1, control == 1
                step = 3 + size
            else:                       # an LZMA chunk; 0xE0 and above empties the dictionary first
                size, reset = ((control & 0x1F) << 16 | int.from_bytes(head[1:3], "big")) + 1, control >= 0xE0
                step = 5 + (control >= 0xC0) + int.from_bytes(head[3:5], "big") + 1
            if reset:
                out.append((pos, at))
            elif not out:
                raise ValueError(f"{url}: the LZMA2 stream at byte {at} does not start with an empty dictionary")
            pos, at = pos + size, at + step
    if pos < upto or at > end:
        raise ValueError(f"{url}: the LZMA2 chunks of the folder at byte {folder.offset} end at byte {pos} of "
                         f"its unpacked stream (byte {at} of the archive), before byte {upto}")
    return out


class _Stream:
    """A folder's unpacked stream, read at any offset. It is unpacked forward from the restart point before the
    bytes asked for, and the last KEEP bytes unpacked are kept: a read ahead goes on from where the last one
    stopped, and only a read behind the kept bytes, or beyond the next restart point, starts a decoder again."""

    def __init__(self, path: Path, folder: _Folder, url: str, upto: int) -> None:
        self._folder, self._url = folder, url
        self._starts = _restarts(path, folder, url, upto)
        self._fh = open(path, "rb", buffering=0)
        self._decoder: lzma.LZMADecompressor | None = None
        self._buf = bytearray()     # the unpacked bytes from _base on
        self._base = 0              # offset in the unpacked stream of _buf's first byte
        self._packed = 0            # offset in the archive of the next packed byte to give the decoder

    def close(self) -> None:
        self._decoder, self._buf = None, bytearray()
        self._fh.close()

    def read(self, offset: int, size: int) -> bytes:
        end = offset + size
        if offset < 0 or size < 0 or end > self._folder.size:
            raise ValueError(f"{self._url}: bytes {offset}..{end} are outside the folder's {self._folder.size}")
        short = ValueError(f"{self._url}: the 7z folder at byte {self._folder.offset} ends before byte {end} of "
                           "its unpacked stream")
        if not self._starts:        # a stored folder: the member's bytes lie in the archive as they are
            self._fh.seek(self._folder.offset + offset)
            data = self._fh.read(size)
            if len(data) != size:
                raise short
            return data
        start, packed = self._starts[bisect_right(self._starts, offset, key=lambda s: s[0]) - 1]
        if self._decoder is None or offset < self._base or start > self._base + len(self._buf):
            self._decoder = _decoder(self._folder, self._url)
            self._buf, self._base, self._packed = bytearray(), start, packed
        while self._base + len(self._buf) < end:
            data = b""
            if self._decoder.eof:
                raise short
            if self._decoder.needs_input:
                self._fh.seek(self._packed)
                data = self._fh.read(min(PIECE, self._folder.offset + self._folder.packed - self._packed))
                self._packed += len(data)
                if not data:
                    raise short
            try:
                self._buf += self._decoder.decompress(data, PIECE)
            except lzma.LZMAError as e:
                raise ValueError(f"{self._url}: the 7z folder at byte {self._folder.offset} does not unpack: "
                                 f"{e}") from e
            drop = min(len(self._buf) - KEEP, offset - self._base)      # never the bytes asked for
            if drop > 0:
                del self._buf[:drop]
                self._base += drop
        return bytes(self._buf[offset - self._base:end - self._base])


class _MemberFile(stdio.RawIOBase):
    """One member's bytes as a read-only seekable file, for tifffile."""

    def __init__(self, stream: _Stream, member: _Member, name: str):
        super().__init__()
        self._stream, self._offset, self._size, self._pos, self.name = stream, member.offset, member.size, 0, name

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        self._pos = max(0, pos + (0, self._pos, self._size)[whence])
        return self._pos

    def readinto(self, b: bytearray) -> int:
        n = max(0, min(len(b), self._size - self._pos))
        b[:n] = self._stream.read(self._offset + self._pos, n)
        self._pos += n
        return n


def _voxel_size(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """The calibration of an ImageJ TIFF in nm: `unit` and `spacing` of its description, and the X and Y
    resolution tags as pixels per unit. None unless the unit is a length this reader knows; an axis the file
    does not calibrate is left out. Other TIFFs state print resolution (dpi), which is not a pixel size."""
    meta = tif.imagej_metadata or {}
    unit = UNITS.get(str(meta.get("unit", "")).strip())
    if unit is None:
        return None
    out: dict[str, float] = {}
    for axis, tag in (("x", 282), ("y", 283)):
        value = tif.pages.first.tags.valueof(tag)
        if isinstance(value, tuple) and len(value) == 2 and value[0] > 0 and value[1] > 0:
            out[axis] = unit * value[1] / value[0]
    spacing = meta.get("spacing")
    if "z" in axes and isinstance(spacing, (int, float)) and spacing > 0:
        out["z"] = unit * float(spacing)
    return out or None


class _Var(NamedTuple):
    """A top-level variable as its header gives it."""
    name: str
    mclass: int
    flags: int
    dims: tuple[int, ...]
    at: int             # offset in the file of the top-level element's body (after its 8-byte tag)
    nbytes: int         # that body's length
    compressed: bool    # the body is a zlib stream holding the miMATRIX element

    def describe(self) -> str:
        kind = "logical" if self.flags & LOGICAL else CLASSES.get(self.mclass, f"class {self.mclass}")
        return f"{self.name!r} ({kind} {list(self.dims)})"


class _Cell(NamedTuple):
    """One parsed array: a number (the first value of a real numeric array, with how many it has), a text, or
    neither (`kind` then says what it is: 'cell', 'struct', 'java.lang.String', 'empty', ...)."""
    kind: str                       # 'number', 'logical', 'text' or what else it is
    value: float | str | None
    count: int                      # elements of the array


def _tag(buf: Buffer, pos: int) -> tuple[int, int, int, int]:
    """(type, byte count, data offset, next element's offset) of the sub-element whose tag is at `pos`. A small
    element (1 to 4 data bytes) packs type and count into the first word and the data into the second."""
    word, = struct.unpack_from("<I", buf, pos)
    if word >> 16:
        if word >> 16 > 4:
            raise ValueError(f"a small data element of {word >> 16} bytes")
        return word & 0xFFFF, word >> 16, pos + 4, pos + 8
    n, = struct.unpack_from("<I", buf, pos + 4)
    if pos + 8 + n > len(buf):
        raise ValueError(f"an element of {n} bytes at byte {pos} of {len(buf)}")
    return word, n, pos + 8, pos + 8 + n + (-n % 8)


def _preamble(buf: Buffer, pos: int, whole: bool = True) -> tuple[int, int, tuple[int, ...], str, int, int] | None:
    """What the miMATRIX element at `pos` says before its data: (class, flags, dimensions, name, offset of what
    follows the name, offset of the next element). None for an empty element. An opaque object has no dimensions;
    its name is followed by its type and class names. `whole` False: `buf` holds only the start of the element."""
    mtype, n = struct.unpack_from("<II", buf, pos)
    if mtype != MI_MATRIX:
        raise ValueError(f"an element of type {mtype} where a miMATRIX ({MI_MATRIX}) belongs")
    if whole and pos + 8 + n > len(buf):
        raise ValueError(f"a miMATRIX of {n} bytes at byte {pos} of {len(buf)}")
    after = pos + 8 + n + (-n % 8)
    if n == 0:
        return None
    t, n, start, pos = _tag(buf, pos + 8)
    if t != MI_UINT32 or n != 8:
        raise ValueError(f"array flags of type {t} and {n} bytes, not miUINT32 and 8")
    word, = struct.unpack_from("<I", buf, start)
    mclass, flags = word & 0xFF, (word >> 8) & 0xFF
    dims: tuple[int, ...] = ()
    if mclass != OPAQUE:
        t, n, start, pos = _tag(buf, pos)
        if t != MI_INT32 or n % 4:
            raise ValueError(f"dimensions of type {t} and {n} bytes, not miINT32")
        dims = struct.unpack_from(f"<{n // 4}i", buf, start)
        if min(dims, default=0) < 0:
            raise ValueError(f"dimensions {list(dims)}")
    t, n, start, pos = _tag(buf, pos)
    if t != MI_INT8:
        raise ValueError(f"a name of type {t}, not miINT8")
    return mclass, flags, dims, bytes(buf[start:start + n]).decode("latin-1"), pos, after


def _values(buf: Buffer, pos: int, count: int) -> np.ndarray:
    """The `count` stored values of the numeric sub-element at `pos` (MATLAB may store a class in a narrower
    type when the values fit)."""
    t, n, start, _ = _tag(buf, pos)
    if t not in STORED:
        raise ValueError(f"data of type {t}, not a numeric type")
    stored = np.dtype(STORED[t])
    if n != count * stored.itemsize:
        raise ValueError(f"{n} bytes of {stored} where {count} values belong")
    return np.frombuffer(buf, stored, count, start)


def _text(buf: Buffer, pos: int, count: int) -> str:
    t, n, start, _ = _tag(buf, pos)
    if t == MI_UTF8:
        return bytes(buf[start:start + n]).decode("utf-8", "replace")
    return "".join(chr(int(c)) for c in _values(buf, pos, count))


def _cell(buf: Buffer, pos: int) -> tuple[_Cell, int]:
    """The array whose miMATRIX element is at `pos`, and the offset of the element after it. Arrays inside it (a
    cell's cells, a struct's fields) are stepped over, not parsed."""
    pre = _preamble(buf, pos)
    if pre is None:
        return _Cell("empty", None, 0), pos + 8
    mclass, flags, dims, _, data, after = pre
    count = math.prod(dims)
    if mclass == OPAQUE:
        # an object of another runtime: the two names after its own are its type ('java') and its class
        _, n, start, nxt = _tag(buf, data)
        _, n, start, _ = _tag(buf, nxt)
        return _Cell(bytes(buf[start:start + n]).decode("latin-1") or "opaque", None, 1), after
    if mclass == CHAR:
        return _Cell("text", _text(buf, data, count) if count else "", count), after
    if mclass in NUMERIC and not flags & COMPLEX:
        if not count:
            return _Cell("empty", None, 0), after
        kind = "logical" if flags & LOGICAL else "number"
        return _Cell(kind, float(_values(buf, data, count)[0]), count), after
    return _Cell("complex" if mclass in NUMERIC else CLASSES.get(mclass, f"class {mclass}"), None, count), after


def _cells(buf: Buffer, var: _Var, url: str) -> list[_Cell]:
    """The cells of the cell array `var`, in MATLAB's order (columns first)."""
    pre = _preamble(buf, 0)
    if pre is None or pre[0] != CELL:
        raise ValueError(f"{url}: variable {var.describe()} is not a cell array")
    pos, out = pre[4], []
    for _ in range(math.prod(pre[2])):
        cell, pos = _cell(buf, pos)
        out.append(cell)
    return out


class _Mat:
    """A MATLAB v5 MAT-file: its named variables by their headers, and the body of one inflated when asked."""

    def __init__(self, data: bytes, url: str) -> None:
        if len(data) < MAT_HEADER or data[:len(MAGIC)] != MAGIC:
            raise ValueError(f"{url}: not a MATLAB v5 MAT-file: it starts {data[:20]!r}")
        if data[126:128] != b"IM":
            raise ValueError(f"{url}: endian indicator {data[126:128]!r}, not b'IM': a big-endian (b'MI') or "
                             "damaged MAT-file, which this snippet does not read")
        self.url, self._data = url, data
        self.vars: dict[str, _Var] = {}
        view, pos = memoryview(data), MAT_HEADER
        while pos < len(data):
            try:
                mtype, n = struct.unpack_from("<II", data, pos)
                if pos + 8 + n > len(data):
                    raise ValueError(f"its {n} bytes run past the end of the file ({len(data)} bytes)")
                if mtype == MI_COMPRESSED:
                    pre = _preamble(zlib.decompressobj().decompress(view[pos + 8:pos + 8 + n], HEAD), 0, False)
                elif mtype == MI_MATRIX:
                    pre = _preamble(view[pos:pos + min(8 + n, HEAD)], 0, False)
                else:
                    raise ValueError(f"type {mtype}, neither miMATRIX ({MI_MATRIX}) nor miCOMPRESSED "
                                     f"({MI_COMPRESSED})")
            except (ValueError, struct.error, zlib.error) as e:
                raise ValueError(f"{url}: the element at byte {pos} is not a MAT v5 variable: {e}") from None
            if pre is not None and pre[3]:              # an unnamed element is MATLAB's own (the subsystem data)
                self.vars.setdefault(pre[3], _Var(pre[3], pre[0], pre[1], pre[2], pos + 8, n,
                                                  mtype == MI_COMPRESSED))
            pos += 8 + n        # top-level elements follow each other without padding

    def listing(self) -> str:
        rows = [v.describe() for v in self.vars.values()]
        more = f", … ({len(rows)} in all)" if len(rows) > LISTED else ""
        return f"the file holds {', '.join(rows[:LISTED]) or 'no variables'}{more}"

    def body(self, var: _Var) -> Buffer:
        """The variable's miMATRIX element, inflated."""
        raw = memoryview(self._data)
        if not var.compressed:
            return raw[var.at - 8:var.at + var.nbytes]
        try:
            buf = zlib.decompressobj().decompress(raw[var.at:var.at + var.nbytes], TABLE_MAX + 1)
        except zlib.error as e:
            raise ValueError(f"{self.url}: variable {var.describe()} is damaged: {e}") from None
        if len(buf) > TABLE_MAX:
            raise ValueError(f"{self.url}: variable {var.describe()} inflates to more than {TABLE_MAX} bytes, "
                             "which is not a table of positions")
        return buf

    def cells(self, name: str) -> tuple[_Var, list[_Cell]]:
        var = self.vars.get(name)
        if var is None or var.mclass != CELL or len(var.dims) != 2:
            found = f"{var.describe()} is not a 2-D cell array" if var is not None else f"it has no {name!r}"
            raise ValueError(f"{self.url}: {found}; this snippet reads a RoiEdit3D result, whose table is the "
                             f"cell array {TABLE!r} (one row per nucleus) with the names of its columns in the "
                             f"cell array {COLUMNS!r}. {self.listing().capitalize()}")
        try:
            return var, _cells(self.body(var), var, self.url)
        except (struct.error, IndexError) as e:
            raise ValueError(f"{self.url}: variable {var.describe()} is damaged: {e}") from None

    def single(self, name: str) -> _Cell | None:
        """A text or numeric variable, None when the file has none of that name or it is another kind."""
        var = self.vars.get(name)
        if var is None or not (var.mclass == CHAR or var.mclass in NUMERIC):
            return None
        try:
            return _cell(self.body(var), 0)[0]
        except (ValueError, struct.error, IndexError):
            return None

    def numbers(self, name: str) -> list[float] | None:
        """A real numeric variable's values, None when the file has none of that name."""
        var = self.vars.get(name)
        if var is None or var.mclass not in NUMERIC or var.flags & COMPLEX:
            return None
        try:
            buf = self.body(var)
            pre = _preamble(buf, 0)
            return None if pre is None else _values(buf, pre[4], math.prod(var.dims)).tolist()
        except (ValueError, struct.error, IndexError):
            return None


def _grid(tif: tifffile.TiffFile, url: str) -> tuple[int, int, int]:
    """The z, y, x shape of the TIFF's first series: slices, rows, columns. Its channels are not an axis of the
    label, and axes of length 1 are dropped as the readers of the raw drop them."""
    s = tif.series[0]
    kept = [(TIFF_AXIS.get(a, "?"), int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
    kept = [(a, n) for a, n in kept if a != "c"]
    if "".join(a for a, _ in kept) != "zyx":
        raise ValueError(f"{url}: the TIFF's first series is {tuple(s.shape)} with tifffile axes {s.axes!r}, not a "
                         "stack of slices (z, y, x, with or without channels); the positions have an x, a y and "
                         "a z, and are marked on such a stack only")
    return kept[0][1], kept[1][1], kept[2][1]


def _ball(radius: int) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """The voxel offsets (dz, dy, dx) within `radius`, in groups of equal distance, the farthest group first."""
    d = np.arange(-radius, radius + 1)
    dz, dy, dx = (v.ravel() for v in np.meshgrid(d, d, d, indexing="ij"))
    d2 = dz * dz + dy * dy + dx * dx
    return [(dz[d2 == v], dy[d2 == v], dx[d2 == v]) for v in np.unique(d2[d2 <= radius * radius])[::-1].tolist()]


class _Points:
    """zyx instance ids: each kept row's number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], rows: np.ndarray, at: np.ndarray, radius: int,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
        order = np.lexsort((rows, flat))                    # by voxel, z first, and by row number inside a voxel
        first = np.ones(order.size, bool)
        first[1:] = flat[order][1:] != flat[order][:-1]     # the lowest row number of each voxel
        order = order[first]
        self._ids = rows[order].astype(np.uint32)
        self._y, self._x = at[order, 1], at[order, 2]
        self._start = np.searchsorted(at[order, 0], np.arange(shape[0] + 1))   # plane k: [_start[k], _start[k+1])
        self._ball = _ball(radius)
        self.n_rows: int = int(rows.size)                   # rows marked
        self.n_outside: int = 0                             # rows left out because they lie outside the grid
        self.n_voxels: int = int(order.size)                # voxels they mark at radius 0

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxels, and the lower row number of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        width = x1 - x0
        for dz, dy, dx in self._ball:                       # nearer groups are painted later, over farther ones
            where, ids = [], []
            for oz, oy, ox in zip(dz.tolist(), dy.tolist(), dx.tolist()):
                p = k - oz                                  # the plane whose points reach plane k by this offset
                if not 0 <= p < self.shape[0]:
                    continue
                a, b = int(self._start[p]), int(self._start[p + 1])
                y, x = self._y[a:b] + oy, self._x[a:b] + ox
                inside = (y >= y0) & (y < y1) & (x >= x0) & (x < x1)
                where.append((y[inside] - y0) * width + (x[inside] - x0))
                ids.append(self._ids[a:b][inside])
            if not where:
                continue
            flat, value = np.concatenate(where), np.concatenate(ids)
            order = np.lexsort((value, flat))
            flat, value = flat[order], value[order]
            first = np.ones(flat.size, bool)
            first[1:] = flat[1:] != flat[:-1]               # of the points equally near a voxel, the lowest row
            out.reshape(-1)[flat[first]] = value[first]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out


class _Table:
    """The table of a RoiEdit3D result: its cells by row and column, and its columns by name."""

    def __init__(self, mat: _Mat) -> None:
        var, cells = mat.cells(TABLE)
        names_var, names = mat.cells(COLUMNS)
        self.url, self.rows, self.width = mat.url, int(var.dims[0]), int(var.dims[1])
        self.names = [c.value if c.kind == "text" else f"<{c.kind}>" for c in names]
        if len(self.names) != self.width:
            raise ValueError(f"{mat.url}: {COLUMNS!r} names {len(self.names)} columns and {TABLE!r} has "
                             f"{self.width} ({var.describe()}, {names_var.describe()}); the columns are found "
                             "by their names, so the two must agree")
        if not 1 <= self.rows <= ID_MAX:
            raise ValueError(f"{mat.url}: {var.describe()} has {self.rows} rows; a row is painted as its number, "
                             f"1 to {ID_MAX}, so there is nothing to mark")
        self._cells = cells                 # MATLAB's order: column j is cells[j * rows:(j + 1) * rows]

    def column(self, j: int) -> list[_Cell]:
        return self._cells[j * self.rows:(j + 1) * self.rows]

    def _summary(self, j: int) -> str:
        col = self.column(j)
        kinds = sorted({c.kind for c in col})
        if kinds in (["number"], ["logical"]) and all(c.count == 1 for c in col):
            lo, hi = min(c.value for c in col), max(c.value for c in col)
            return f"{kinds[0]}s {lo:g} to {hi:g}" if lo != hi else f"{kinds[0]} {lo:g}"
        return " and ".join(kinds)

    def offered(self) -> str:
        cols = [f"{n!r} ({self._summary(j)})" for j, n in enumerate(self.names)]
        more = f", … ({len(cols)} in all)" if len(cols) > LISTED else ""
        return (f"{self.url}: {TABLE!r} has {self.rows} rows and the {self.width} columns "
                f"{', '.join(cols[:LISTED])}{more}")

    def numbers(self, name: str) -> np.ndarray:
        """The column `name`, as one finite number per row."""
        if self.names.count(name) != 1:
            raise ValueError(f"the table has {self.names.count(name)} columns named {name!r}; this snippet reads a "
                             f"row's position from the columns {', '.join(POSITION)} of a RoiEdit3D table (along "
                             f"the image's columns, rows and slices). {self.offered()}")
        col = self.column(self.names.index(name))
        bad = [i for i, c in enumerate(col) if c.kind != "number" or c.count != 1 or not math.isfinite(c.value)]
        if bad:
            c = col[bad[0]]
            raise ValueError(f"{len(bad)} of the {self.rows} rows have no single finite number in column {name!r}, "
                             f"the first row {bad[0] + 1} ({c.kind}, {c.count} values); such a row has no voxel. "
                             f"{self.offered()}")
        return np.array([c.value for c in col], np.float64)

    def frames(self) -> list[tuple[int, int]]:
        """The values of the column 'frame' (the tool's time frames) with their row counts; empty without it."""
        if self.names.count(FRAME) != 1:
            return []
        col = self.column(self.names.index(FRAME))
        if any(c.kind != "number" or c.count != 1 for c in col):
            return []
        values, counts = np.unique(np.array([c.value for c in col]), return_counts=True)
        return [(int(v), int(n)) for v, n in zip(values.tolist(), counts.tolist())]


def _flag(mat: _Mat, name: str) -> bool:
    """A logical or numeric variable's first value as a yes or no; no when the file has none of that name."""
    values = mat.numbers(name)
    return bool(values) and bool(values[0])


def _said(mat: _Mat) -> str:
    """What the file says the tool did to the stack, for an error."""
    angle = mat.numbers(ANGLE)
    flags = [f for f in (ALIGN, TURN_X, TURN_Y) + UNREAD if _flag(mat, f)]
    return (f"{mat.url} says: {', '.join(flags) or 'no flag set'}; {ANGLE} "
            f"{angle[0] if angle else 'not given'} (radians)")


def _acquired(xyz: np.ndarray, mat: _Mat, shape: tuple[int, int, int]) -> np.ndarray:
    """The positions `xyz` (rows x (x, y, z), counted from 1) of the stack as the tool showed it, on the stack as
    acquired, of `shape` (slices, rows, columns): the tool's steps undone, the last one first."""
    nz, ny, nx = shape
    unread = [f for f in UNREAD if _flag(mat, f)]
    if unread:
        raise ValueError(f"{mat.url} has {', '.join(unread)} set. This snippet undoes {ALIGN}, {TURN_X}, {TURN_Y} "
                         f"and {ANGLE}, whose effect on the positions was measured on files that have them; "
                         f"{', '.join(UNREAD)} were set in none, so what they do to a position is not known and "
                         f"the rows cannot be put on the stack as acquired. {_said(mat)}. (params.grid "
                         "'displayed' takes the positions as they stand, for a TIFF that is the image as the tool "
                         "showed it)")
    p = xyz.copy()
    angle = mat.numbers(ANGLE)
    r = float(angle[0]) if angle else 0.0
    if not math.isfinite(r):
        raise ValueError(f"{mat.url}: {ANGLE} is {r}, not an angle")
    if r:
        if _flag(mat, TURN_Y):
            raise ValueError(f"{mat.url} has both {TURN_Y} and a {ANGLE} ({r} radians). The two do not commute, "
                             "and no file this snippet was written on has both, so their order is not known and "
                             f"the rows cannot be put on the stack as acquired. {_said(mat)}")
        um = mat.numbers(SCALING)
        if um is None or len(um) != 3 or not all(math.isfinite(v) and v > 0 for v in um):
            raise ValueError(f"{mat.url}: {ANGLE} is {r} radians, a turn about x measured in micrometres, and the "
                             f"file's {SCALING!r} is {um}, not three positive numbers (x, y, z micrometres per "
                             "voxel)")
        ratio, c, s = um[2] / um[1], math.cos(r), math.sin(r)
        u, v = p[:, 1] - (ny + 1) / 2, (p[:, 2] - (nz + 1) / 2) * ratio
        p[:, 1], p[:, 2] = c * u + s * v + (ny + 1) / 2, (c * v - s * u) / ratio + (nz + 1) / 2
    if _flag(mat, TURN_X):
        p[:, 1], p[:, 2] = ny + 1 - p[:, 1], nz + 1 - p[:, 2]
    if _flag(mat, TURN_Y):
        p[:, 0], p[:, 2] = nx + 1 - p[:, 0], nz + 1 - p[:, 2]
    if _flag(mat, ALIGN):
        var, flat = mat.vars.get(SHIFTS), mat.numbers(SHIFTS)
        if var is None or flat is None or tuple(var.dims) != (2, nz) or not all(math.isfinite(v) for v in flat):
            found = "no such variable" if var is None else var.describe()
            raise ValueError(f"{mat.url} has {ALIGN} set, so its positions are on slices shifted by {SHIFTS!r}, "
                             f"which must be 2 x {nz} finite numbers (the x and the y shift of each of the TIFF's "
                             f"{nz} slices); the file has {found}. The TIFF is not this table's image")
        shifts = np.array(flat, np.float64).reshape(nz, 2)          # MATLAB's order: the two shifts of a slice
        k = np.clip(np.floor(p[:, 2] - 0.5), 0, nz - 1).astype(np.int64)
        p[:, 0] -= shifts[k, 0]
        p[:, 1] -= shifts[k, 1]
    return p


def _pick(members: list[_Member], pattern: object, param: str, what: str, suffixes: tuple[str, ...],
          url: str) -> _Member:
    """The one member whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`).
    Anything else raises with the names to choose from: the members with one of `suffixes`."""
    kind = [m for m in members if m.name.lower().endswith(suffixes)]
    if not isinstance(pattern, str) or not pattern:
        found: list[_Member] = []
        why = f"params.{param} must be {what}'s member name or a glob that matches it alone, got {pattern!r}"
    else:
        found = [m for m in members if fnmatchcase(m.name, pattern)]
        if len(found) == 1:
            return found[0]
        why = (f"params.{param} {pattern!r} matches {len(found)} members of {url}; it must match {what} alone"
               if found else f"no member of {url} matches params.{param} {pattern!r}")
    shown = found or kind or members
    names = [f"{m.name} ({m.size} bytes)" for m in shown[:SHOWN]]
    more = "" if len(shown) <= SHOWN else f" (the first {SHOWN} of {len(shown)})"
    raise ValueError(f"{why}. The archive has {len(members)} members with bytes, {len(kind)} of them "
                     f"{' or '.join('*' + s for s in suffixes)}; to choose from{more}: {names}")


def open_array(src: Source, io: IO) -> Array:
    radius, grid = src.params.get("radius", 0), src.params.get("grid", GRIDS[0])
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if grid not in GRIDS:
        raise ValueError(f"params.grid must be one of {list(GRIDS)}, got {grid!r}: 'acquired' (the default) puts "
                         "the rows on the stack as acquired, <imname><imext>, by undoing what the file says the "
                         "tool did to it; 'displayed' takes the positions as they stand")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"{NAME}: urls must be the one plain url of a 7z archive, the MAT-file named by "
                         "params.members and the TIFF by params.image (not <url>::<member>, which is a zip "
                         f"member's address), got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range: the whole archive, staged once
    folders, members = _archive(path, url)
    streams: dict[int, _Stream] = {}

    def stream(member: _Member) -> _Stream:
        if member.folder not in streams:
            streams[member.folder] = _Stream(path, folders[member.folder], url, folders[member.folder].size)
        return streams[member.folder]

    try:
        member = _pick(members, src.params.get("members"), "members", "the RoiEdit3D MAT-file", (".mat",), url)
        if member.size > MAT_MAX:
            raise ValueError(f"{url}::{member.name} has {member.size} bytes, more than the {MAT_MAX} this snippet "
                             "takes for a table of positions; params.members names the MAT-file, not the image")
        head = stream(member).read(member.offset, min(MAT_HEADER, member.size))
        if head[:8] == b"\x89HDF\r\n\x1a\n" or head[:10] == b"MATLAB 7.3":
            raise ValueError(f"{url}::{member.name} is a MATLAB v7.3 file (HDF5), which this snippet does not read")
        mat = _Mat(stream(member).read(member.offset, member.size), f"{url}::{member.name}")
        table = _Table(mat)
        xyz = np.stack([table.numbers(name) for name in POSITION], axis=1)         # rows x (x, y, z)
        frames = table.frames()
        if len(frames) > 1:
            has = ", ".join(f"{v} ({n} rows)" for v, n in frames[:LISTED])
            raise ValueError(f"{mat.url}: the table holds the rows of {len(frames)} time frames (column "
                             f"{FRAME!r}: {has}), a time lapse; this snippet marks the rows of a still stack")

        # the image the table belongs to: <imname><imext>, beside the MAT-file
        name, ext = mat.single(IMAGE), mat.single(EXTENSION)
        own = (name.value + (ext.value if ext is not None and ext.kind == "text" else "")
               if name is not None and name.kind == "text" and name.value else None)
        wanted = src.params.get("image")
        if wanted is None and own is not None:
            beside = member.name.rpartition("/")[0]
            wanted = f"{beside}/{own}" if beside else own
            if not any(m.name == wanted for m in members):
                tiffs = [m.name for m in members if m.name.lower().endswith((".tif", ".tiff"))]
                near = [t for t in tiffs if t.rpartition("/")[2].startswith(name.value)] or tiffs
                raise ValueError(f"{mat.url} is the table of the image {own!r} ({IMAGE!r} and {EXTENSION!r}), and "
                                 f"{url} has no member {wanted!r}. Its positions are on that stack as the tool "
                                 "showed it. To mark them on another TIFF of the archive that is the image as "
                                 "shown (an <imname>_aligned.tif), name it with params.image and set params.grid "
                                 f"to 'displayed'. TIFF members to choose from: {near[:SHOWN]}"
                                 f"{'' if len(near) <= SHOWN else f' (the first {SHOWN} of {len(near)})'}")
        image = _pick(members, wanted, "image", "the TIFF stack", (".tif", ".tiff"), url)
        if grid == GRIDS[0] and own is not None and image.name.rpartition("/")[2] != own:
            raise ValueError(f"{mat.url} is the table of the image {own!r}, and params.image names {image.name!r}. "
                             "With params.grid 'acquired' the rows are put on the stack as acquired by undoing "
                             f"what the file says the tool did to {own!r}, which holds for that file alone. For a "
                             "TIFF that is the image as the tool showed it, set params.grid to 'displayed'. "
                             f"{_said(mat)}")
        grid_url = f"{url}::{image.name}"
        if stream(image).read(image.offset, min(4, image.size)) not in TIFF:
            raise ValueError(f"{grid_url}: not a TIFF file; params.image names the stack the rows are marked on")
        with tifffile.TiffFile(_MemberFile(stream(image), image, grid_url)) as tif:
            shape = _grid(tif, grid_url)
            voxel_size_nm = _voxel_size(tif, "zyx")
    finally:
        for s in streams.values():
            s.close()

    # the centre of the first voxel is 1, so voxel 1 spans 0.5 to 1.5
    placed = _acquired(xyz, mat, shape) if grid == GRIDS[0] else xyz
    at = np.floor(placed[:, ::-1] - 0.5)                    # rows x (z, y, x), 0-based
    inside = ((at >= 0) & (at < np.array(shape))).all(axis=1)
    outside = np.flatnonzero(~inside)
    if outside.size > OUTSIDE_MAX * table.rows:
        i = int(outside[0])
        lo, hi = xyz.min(axis=0), xyz.max(axis=0)
        span = ", ".join(f"{n} {lo[k]:.2f} to {hi[k]:.2f}" for k, n in enumerate(POSITION))
        raise ValueError(f"{outside.size} of the {table.rows} rows of {mat.url} fall outside {grid_url}, which is "
                         f"zyx {list(shape)}: the first is row {i + 1} at zyx {at[i].astype(np.int64).tolist()} "
                         f"(counted from 0, grid {grid!r}). The table's positions span {span}, counted from 1. A "
                         f"few rows at the faces are left out (up to {OUTSIDE_MAX:.0%} of the rows); this many "
                         "means the TIFF is not the image the positions belong to, or params.grid does not fit "
                         f"it. {_said(mat)}")
    rows = np.arange(1, table.rows + 1, dtype=np.int64)
    points = _Points(shape, rows[inside], at[inside].astype(np.int64), radius, voxel_size_nm)
    points.n_outside = int(outside.size)
    return points
