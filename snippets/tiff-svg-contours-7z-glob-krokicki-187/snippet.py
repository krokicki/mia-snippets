"""TIFF images and the SVG contours drawn on them, both members of one 7z archive, chosen by glob.

`members` names the array's files. TIFF members (told by their first bytes) are an image stack, one member per
z plane, a colour TIFF's samples a `c` axis (`zcyx`). SVG members are label planes: the region each selected
`<path>` encloses is filled with an instance id on the pixel grid of the TIFF with the same stem, which
`pair_members` names. With `pair_members` an array keeps the stems both globs match, in stem order, so the image
and label arrays of one binding hold the same windows in the same order.

A 7z archive packs its members into folders, each one compressed stream that only unpacks from its first byte.
The header at the end of the archive says which folder holds which member, so the header and the folders of the
chosen members are read by range (`io.open`) and nothing else is; `read` unpacks a folder forward to the member
it is asked for. Each array keeps its place in the stream and the members of its own it has passed, so a folder
is unpacked once per array however the planes are asked for, as long as the array's members fit in KEEP bytes.
"""
import lzma
import math
import re
import struct
import zlib
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable, Iterator, NamedTuple
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFFS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")    # classic and BigTIFF, either byte order
TOL = 0.05                      # pixels a flattened curve may lie from the curve it stands for
SEGMENTS = 1 << 16              # the most straight pieces one curve is cut into
CELLS = 1 << 22                 # rows x edges tested at a time while a path is filled
SKIPPED = ("defs", "title", "desc", "metadata", "style")     # SVG elements that draw nothing themselves
NUMBER = re.compile(r"[\s,]*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
FLAG = re.compile(r"[\s,]*([01])")
COMMAND = re.compile(r"[\s,]*([MmLlHhVvCcSsQqTtAaZz])")
BLANK = re.compile(r"[\s,]*\Z")
CALL = re.compile(r"[\s,]*(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^()]*)\)")
NUMBERED = re.compile(r"\s*#\d+\Z")     # what GIMP appends to the name of a second, third, ... path of one name

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
READ = 1 << 25                  # bytes read from the archive at a time: a few range requests side by side
PIECE = 1 << 20                 # bytes unpacked at a time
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
            data = fh.read(min(READ, packed))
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


def _archive(fh: BinaryIO, url: str) -> tuple[list[_Folder], list[_Member]]:
    """The folders of a 7z archive and its members that have bytes (directories and empty files have none), in
    the archive's order."""
    fh.seek(0)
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

    def __init__(self, fh: BinaryIO, folder: _Folder, url: str):
        self._pieces, self._piece, self._url = _unpacked(fh, folder, url), b"", url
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


class _Unpacker:
    """The stored bytes of an array's members. A folder is unpacked forward from where the last read left it,
    and the array's members passed on the way are kept (KEEP bytes at most, the oldest dropped first), so a
    member behind that place comes from memory; only one that was dropped starts the folder again."""

    def __init__(self, fh: BinaryIO, url: str, folders: list[_Folder], members: list[_Member]):
        self._fh, self._url, self._folders, self._members = fh, url, folders, members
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
            run = self._passes[folder] = _Pass(self._fh, self._folders[folder], self._url)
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



def _tiff_plane(data: bytes, url: str, decode: bool) -> tuple[tuple[int, ...], np.dtype, np.ndarray | None]:
    """The one image of a TIFF member as (Y, X) or (C, Y, X): its shape and dtype, and its pixels when `decode`."""
    if data[:4] not in TIFFS:
        raise ValueError(f"{url}: not a TIFF file: header={data[:8]!r}")
    try:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            if len(tif.pages) != 1 or len(tif.series) != 1:
                raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series; this "
                                 "snippet reads one image per member")
            series = tif.series[0]
            axes = series.axes
            if axes not in ("YX", "YXS", "SYX"):
                raise ValueError(f"{url}: a TIFF image with axes {axes!r} {series.shape}; this snippet reads "
                                 "(Y, X) and colour (Y, X, S) or (S, Y, X) images")
            if tif.pages[0].photometric == tifffile.PHOTOMETRIC.PALETTE:
                raise ValueError(f"{url}: a palette TIFF; its stored values are colour indices, which this "
                                 "snippet does not read as an image")
            shape = tuple(series.shape[-1:] + series.shape[:2]) if axes == "YXS" else tuple(series.shape)
            if not decode:
                return shape, np.dtype(series.dtype), None
            a = series.asarray()
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF this snippet can read: {e}") from e
    if axes == "YXS":
        a = np.ascontiguousarray(np.moveaxis(a, 2, 0))      # (Y, X, S) -> (C, Y, X), c in the file's sample order
    return shape, np.dtype(a.dtype), a


def _matrix(text: str | None, where: str) -> np.ndarray:
    """An SVG `transform` attribute as one 3x3 matrix acting on column vectors (x, y, 1)."""
    out, pos = np.eye(3), 0
    while text and not BLANK.match(text, pos):
        m = CALL.match(text, pos)
        if not m:
            raise ValueError(f"{where}: transform {text!r} is not a list of matrix, translate, scale, rotate, "
                             "skewX, skewY")
        pos, name = m.end(), m.group(1)
        try:
            v = [float(s) for s in re.split(r"[\s,]+", m.group(2).strip()) if s]
        except ValueError:
            v = []
        t = np.eye(3)
        if name == "matrix" and len(v) == 6:
            t[:2] = [[v[0], v[2], v[4]], [v[1], v[3], v[5]]]
        elif name == "translate" and len(v) in (1, 2):
            t[:2, 2] = v[0], (v[1] if len(v) == 2 else 0.0)
        elif name == "scale" and len(v) in (1, 2):
            t[0, 0], t[1, 1] = v[0], v[-1]
        elif name == "rotate" and len(v) in (1, 3):
            c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            cx, cy = (v[1], v[2]) if len(v) == 3 else (0.0, 0.0)
            t[:2] = [[c, -s, cx - c * cx + s * cy], [s, c, cy - s * cx - c * cy]]
        elif name == "skewX" and len(v) == 1:
            t[0, 1] = math.tan(math.radians(v[0]))
        elif name == "skewY" and len(v) == 1:
            t[1, 0] = math.tan(math.radians(v[0]))
        else:
            raise ValueError(f"{where}: transform {m.group(0).strip()!r} has the wrong arguments")
        out = out @ t
    if not np.isfinite(out).all():
        raise ValueError(f"{where}: transform {text!r} is not finite")
    return out


def _bezier(p0: tuple[float, float], c1: tuple[float, float], c2: tuple[float, float], p3: tuple[float, float],
            tol: float) -> list[tuple[float, float]]:
    """A cubic Bézier curve as the ends of straight pieces that stay within `tol` of it (without p0)."""
    p = np.array([p0, c1, c2, p3])
    bend = max(float(np.hypot(*(p[0] - 2 * p[1] + p[2]))), float(np.hypot(*(p[1] - 2 * p[2] + p[3]))))
    n = min(SEGMENTS, max(1, math.ceil(math.sqrt(0.75 * bend / tol))))     # |curve - chord| <= 3/4 bend / n^2
    t = (np.arange(1, n + 1) / n)[:, None]
    u = 1 - t
    pts = u ** 3 * p[0] + 3 * u ** 2 * t * p[1] + 3 * u * t ** 2 * p[2] + t ** 3 * p[3]
    return [(float(x), float(y)) for x, y in pts[:-1]] + [p3]


def _arc(p0: tuple[float, float], rx: float, ry: float, turn: float, large: bool, sweep: bool,
         p1: tuple[float, float], tol: float) -> list[tuple[float, float]]:
    """An SVG elliptical arc from p0 to p1 as the ends of straight pieces within `tol` of it (without p0); the
    centre is found as the SVG specification's implementation notes give it."""
    rx, ry = abs(rx), abs(ry)
    if p0 == p1:
        return []
    if not rx or not ry:
        return [p1]
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    dx, dy = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x, y = c * dx + s * dy, -s * dx + c * dy
    grow = math.sqrt(max(1.0, x * x / (rx * rx) + y * y / (ry * ry)))      # radii too short to span the ends
    rx, ry = rx * grow, ry * grow
    below = rx * rx * y * y + ry * ry * x * x
    k = math.sqrt(max(0.0, rx * rx * ry * ry - below) / below) * (-1 if large == sweep else 1)
    cx, cy = k * rx * y / ry, -k * ry * x / rx
    a0 = math.atan2((y - cy) / ry, (x - cx) / rx)
    da = math.atan2((-y - cy) / ry, (-x - cx) / rx) - a0
    if sweep and da < 0:
        da += 2 * math.pi
    elif not sweep and da > 0:
        da -= 2 * math.pi
    step = 2 * math.acos(max(0.0, 1 - tol / max(rx, ry)))                  # a chord's sagitta is then <= tol
    n = min(SEGMENTS, max(1, math.ceil(abs(da) / max(step, 1e-9))))
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    out = []
    for i in range(1, n):
        ex, ey = rx * math.cos(a0 + da * i / n), ry * math.sin(a0 + da * i / n)
        out.append((c * (cx + ex) - s * (cy + ey) + mx, s * (cx + ex) + c * (cy + ey) + my))
    return out + [p1]


def _subpaths(d: str, tol: float, where: str) -> list[np.ndarray]:
    """The subpaths of a path's `d` as (N, 2) arrays of x, y in the path's own units: every SVG path command,
    curves and arcs cut into straight pieces within `tol` of them."""
    pos = 0

    def take(pattern: re.Pattern, what: str) -> str:
        nonlocal pos
        m = pattern.match(d, pos)
        if not m:
            raise ValueError(f"{where}: path data has no {what} at character {pos}: {d[pos:pos + 24]!r}")
        pos = m.end()
        return m.group(1)

    def num() -> float:
        return float(take(NUMBER, "number"))

    subs: list[list[tuple[float, float]]] = []
    pts: list[tuple[float, float]] | None = None
    cur = start = (0.0, 0.0)
    ctrl: tuple[float, float] | None = None     # the last control point, which S and T mirror
    cmd = prev = ""
    while not BLANK.match(d, pos):
        m = COMMAND.match(d, pos)
        if m:
            cmd, pos = m.group(1), m.end()
        elif cmd in ("", "Z", "z"):
            raise ValueError(f"{where}: path data has no command at character {pos}: {d[pos:pos + 24]!r}")
        elif cmd in "Mm":
            cmd = "L" if cmd == "M" else "l"    # further pairs after a moveto are linetos
        low = cmd.lower()
        ox, oy = cur if cmd.islower() else (0.0, 0.0)
        if not subs and low != "m":
            raise ValueError(f"{where}: path data starts with {cmd!r}, not a moveto")
        if low == "z":
            cur, pts = start, None
        elif low == "m":
            cur = start = (num() + ox, num() + oy)
            pts = [cur]
            subs.append(pts)
        else:
            if pts is None:                     # drawing on after a closepath: a new subpath from its start
                pts = [cur]
                subs.append(pts)
            if low == "l":
                cur = (num() + ox, num() + oy)
                pts.append(cur)
            elif low == "h":
                cur = (num() + ox, cur[1])
                pts.append(cur)
            elif low == "v":
                cur = (cur[0], num() + oy)
                pts.append(cur)
            elif low == "a":
                rx, ry, turn = num(), num(), num()
                large, sweep = take(FLAG, "arc flag") == "1", take(FLAG, "arc flag") == "1"
                end = (num() + ox, num() + oy)
                pts.extend(_arc(cur, rx, ry, turn, large, sweep, end, tol))
                cur = end
            else:                               # c, s, q, t: one cubic curve each
                mirrored = (2 * cur[0] - ctrl[0], 2 * cur[1] - ctrl[1]) if ctrl is not None else cur
                if low in "cs":
                    c1 = (num() + ox, num() + oy) if low == "c" else (mirrored if prev in ("c", "s") else cur)
                    c2 = (num() + ox, num() + oy)
                    end = (num() + ox, num() + oy)
                    ctrl = c2
                else:
                    q = (num() + ox, num() + oy) if low == "q" else (mirrored if prev in ("q", "t") else cur)
                    end = (num() + ox, num() + oy)
                    c1 = (cur[0] + 2 * (q[0] - cur[0]) / 3, cur[1] + 2 * (q[1] - cur[1]) / 3)
                    c2 = (end[0] + 2 * (q[0] - end[0]) / 3, end[1] + 2 * (q[1] - end[1]) / 3)
                    ctrl = q
                pts.extend(_bezier(cur, c1, c2, end, tol))
                cur = end
        prev = low
    out = [np.array(p, dtype=np.float64).reshape(-1, 2) for p in subs]
    if not all(np.isfinite(p).all() for p in out):
        raise ValueError(f"{where}: path data has coordinates that are not finite")
    return out


def _inside(subs: list[np.ndarray], shape: tuple[int, int]) -> tuple[int, int, np.ndarray] | None:
    """The pixels whose centres lie inside the outline, by the nonzero winding rule, every subpath closed: the
    first row and column of their bounding box and the mask within it, or None when no pixel is inside. `subs`
    are in pixel units, pixel (row, col) covering [col, col+1) x [row, row+1); a centre on a left or top edge is
    inside, on a right or bottom edge outside."""
    h, w = shape
    a = np.concatenate([p for p in subs]) - 0.5             # pixel centres are now at whole numbers
    b = np.concatenate([np.roll(p, -1, axis=0) for p in subs]) - 0.5
    keep = a[:, 1] != b[:, 1]                               # a level edge crosses no row
    x0, y0, x1, y1 = a[keep, 0], a[keep, 1], b[keep, 0], b[keep, 1]
    if not len(x0):
        return None
    r0, r1 = max(0, math.ceil(min(y0.min(), y1.min()))), min(h, math.floor(max(y0.max(), y1.max())) + 1)
    c0, c1 = max(0, math.ceil(min(x0.min(), x1.min()))), min(w, math.floor(max(x0.max(), x1.max())) + 1)
    if r0 >= r1 or c0 >= c1:
        return None
    slope = (x1 - x0) / (y1 - y0)
    turns = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)      # the winding number changes by this at each column
    block = max(1, CELLS // len(x0))
    for first in range(r0, r1, block):
        rows = np.arange(first, min(r1, first + block), dtype=np.float64)[:, None]
        up, down = (y0 <= rows) & (rows < y1), (y1 <= rows) & (rows < y0)
        ri, ei = np.nonzero(up | down)
        x = x0[ei] + (rows[ri, 0] - y0[ei]) * slope[ei]     # where the edge crosses the row of centres
        col = np.clip(np.ceil(x), c0, c1).astype(np.int64) - c0     # the first centre at or right of it
        np.add.at(turns, (ri + first - r0, col), np.where(up[ri, ei], 1, -1))
    mask = np.cumsum(turns, axis=1)[:, :-1] != 0
    return (r0, c0, mask) if mask.any() else None


def _local(tag: str) -> tuple[str, str]:
    """An element tag as (namespace, local name)."""
    return (tag[1:].partition("}")[0], tag.rpartition("}")[2]) if tag.startswith("{") else ("", tag)


def _svg_paths(data: bytes, grid: tuple[int, int], url: str) -> list[tuple[str, str, np.ndarray]]:
    """Every `<path>` of the SVG file in document order as (id, d, the matrix that takes its units to pixels of
    `grid`), after checking that the file's units are the grid's pixels."""
    if b"<!ENTITY" in data:
        raise ValueError(f"{url}: an SVG file that declares XML entities, which this snippet does not expand")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not well-formed XML: {e}") from e
    space, name = _local(root.tag)
    if name != "svg":
        raise ValueError(f"{url}: the root element is <{name}>, not <svg>")
    h, w = grid
    box = root.get("viewBox")
    try:
        if box is not None:
            got = [float(s) for s in re.split(r"[\s,]+", box.strip())]
        elif root.get("width") is None and root.get("height") is None:
            got = [0.0, 0.0, float(w), float(h)]            # no size stated: nothing says a unit is not a pixel
        else:
            got = [0.0, 0.0] + [float(re.sub(r"px\Z", "", (root.get(k) or "").strip())) for k in ("width", "height")]
    except ValueError:
        got = []
    if got != [0.0, 0.0, float(w), float(h)]:
        raise ValueError(f"{url}: the SVG's viewBox is {box!r} (width {root.get('width')!r}, height "
                         f"{root.get('height')!r}), and the TIFF it pairs with is {w} x {h} pixels: one SVG unit "
                         "must be one pixel of the image (viewBox '0 0 <width> <height>' of the image, or no "
                         "viewBox and width and height in pixels)")
    out: list[tuple[str, str, np.ndarray]] = []

    def walk(el: ElementTree.Element, above: np.ndarray, top: bool) -> None:
        ns, tag = _local(el.tag)
        if ns != space or tag in SKIPPED:       # another vocabulary (Inkscape's, RDF), or nothing drawn
            return
        where = f"{url}: <{tag} id={el.get('id')!r}>"
        m = above @ _matrix(el.get("transform"), where)
        if tag == "path":
            out.append((el.get("id") or "", el.get("d") or "", m))
        elif tag == "g" or top:
            for child in el:
                walk(child, m, False)
        else:
            raise ValueError(f"{where}: this snippet reads the <path> elements of an SVG file, in <g> groups or "
                             "not; a file that draws with other elements (rect, circle, ellipse, polygon, "
                             "polyline, line, use, image, text, a nested svg) is not read")

    walk(root, np.eye(3), True)
    return out


def _name(path_id: str) -> str:
    """A path's name: its id without the ' #2' GIMP appends to the second path of one name."""
    return NUMBERED.sub("", path_id)


def _wanted(paths: list[tuple[str, str, np.ndarray]], globs: list[str]) -> list[tuple[str, str, np.ndarray]]:
    return [p for p in paths if any(fnmatchcase(_name(p[0]), g) for g in globs)]


def _label_plane(data: bytes, grid: tuple[int, int], globs: list[str], url: str) -> np.ndarray:
    """The SVG's selected paths as instance ids on `grid`: id i for the i-th selected path of the file, from 1."""
    masks = []
    for i, (path_id, d, m) in enumerate(_wanted(_svg_paths(data, grid, url), globs), 1):
        where = f"{url}: <path id={path_id!r}>"
        stretch = float(np.linalg.norm(m[:2, :2], 2))       # the most the matrix lengthens anything
        subs = _subpaths(d, TOL / max(stretch, 1e-12), where)
        subs = [p @ m[:2, :2].T + m[:2, 2] for p in subs if len(p) > 1]
        found = _inside(subs, grid) if subs else None
        if found is not None:
            masks.append((int(found[2].sum()), i, found))
    out = np.zeros(grid, np.uint32)
    for _, i, (r0, c0, mask) in sorted(masks, key=lambda t: (-t[0], t[1])):     # the smaller region on top
        out[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask] = i
    return out


class _Stack:
    """One member per z plane (no z axis for a single member), each a (Y, X) or (C, Y, X) plane from `load`."""

    def __init__(self, names: list[str], plane_shape: tuple[int, ...], dtype: np.dtype,
                 load: Callable[[int], np.ndarray]):
        self._names, self._plane_shape, self._load = names, plane_shape, load
        self.dtype = np.dtype(dtype)
        self.axes = ("z" if len(names) > 1 else "") + ("cyx" if len(plane_shape) == 3 else "yx")
        self.shape: tuple[int, ...] = ((len(names),) if len(names) > 1 else ()) + tuple(plane_shape)
        self.access = "plane"           # one member per z plane: any region of it costs the whole member
        self.voxel_size_nm = None       # a TIFF's resolution tags give a print size; an SVG's units are pixels
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: c planes are read one by one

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
        if self._last is None or self._last[0] != k:
            a = self._load(k)
            if a.shape != self._plane_shape or a.dtype != self.dtype:
                raise ValueError(f"{self._names[k]}: {a.dtype} {a.shape} differs from the first member's "
                                 f"{self.dtype} {self._plane_shape}; all members of one array must agree")
            self._last = (k, a)
        return self._last[1]


def _matching(members: list[_Member], pattern: object, url: str, what: str) -> list[_Member]:
    """The members whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`),
    sorted by name."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{what} must be a glob over the archive's member names, got {pattern!r}")
    found = sorted((m for m in members if fnmatchcase(m.name, pattern)), key=lambda m: m.name)
    if not found:
        raise ValueError(f"no member of {url} matches params.{what} {pattern!r}; the archive has {len(members)} "
                         f"members with bytes, in these directories by extension: {_census(members)}")
    return found


def _census(members: list[_Member]) -> dict[str, int]:
    """'<directory>/*.<extension>' -> how many members, for the 40 largest groups."""
    out: dict[str, int] = {}
    for m in members:
        folder, _, base = m.name.rpartition("/")
        key = f"{folder}/*.{base.rsplit('.', 1)[1]}" if "." in base[1:] else f"{folder}/{base}"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda t: -t[1])[:40])


def _stem(name: str) -> str:
    """The member's name without its directories and its last extension."""
    name = name.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _by_stem(members: list[_Member], what: str) -> dict[str, _Member]:
    out: dict[str, _Member] = {}
    for m in members:
        if _stem(m.name) in out:
            raise ValueError(f"params.{what}: {out[_stem(m.name)].name} and {m.name} have the same stem, so "
                             "stems do not pair members; name one directory and one extension in the glob")
        out[_stem(m.name)] = m
    return out


def open_array(src: Source, io: IO) -> Array:
    pair, contours = src.params.get("pair_members"), src.params.get("contours")
    globs = [contours] if isinstance(contours, str) else contours
    if globs is not None and not (isinstance(globs, list) and globs and all(isinstance(g, str) for g in globs)):
        raise ValueError(f"params.contours must be a path name (or a glob over the names) or a list of them, got "
                         f"{contours!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"urls must be the one plain url of a 7z archive, its members named by params.members "
                         f"(not <url>::<member>, which is a zip member's address), got {list(src.urls)}")
    url = src.urls[0]
    try:
        fh = io.open(url)           # the header and the chosen members' folders by range, nothing else
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    folders, members = _archive(fh, url)
    chosen = _matching(members, src.params.get("members"), url, "members")
    others: dict[str, _Member] = {}
    if pair is not None:
        mine, others = _by_stem(chosen, "members"), _by_stem(_matching(members, pair, url, "pair_members"),
                                                             "pair_members")
        chosen = [mine[s] for s in sorted(mine) if s in others]
        if not chosen:
            raise ValueError(f"no stem (name without directories and extension) is matched by both "
                             f"params.members ({len(mine)} members, first {sorted(mine)[:2]}) and "
                             f"params.pair_members ({len(others)}, first {sorted(others)[:2]})")
    names = [f"{url}::{m.name}" for m in chosen]
    grid_of = others.get(_stem(chosen[0].name))             # what plane 0 pairs with: an SVG array's grid
    wanted = chosen + ([grid_of] if grid_of is not None else [])
    for folder in sorted({m.folder for m in wanted}):
        _decoder(folders[folder], url)      # a folder this reader cannot unpack is refused here, not at a read
    unpacker = _Unpacker(fh, url, folders, wanted)
    first = unpacker.data(0)
    if first[:4] in TIFFS:
        if globs is not None:
            raise ValueError(f"{names[0]}: a TIFF; params.contours selects the paths of SVG members, drop it")
        shape, dtype, _ = _tiff_plane(first, names[0], False)
        return _Stack(names, shape, dtype, lambda k: _tiff_plane(unpacker.data(k), names[k], True)[2])
    if b"<svg" not in first[:4096]:
        raise ValueError(f"{names[0]}: neither a TIFF nor an SVG file: header={first[:8]!r}")
    if grid_of is None:
        raise ValueError(f"{names[0]}: an SVG file; params.pair_members must give the glob of the TIFF members "
                         "the contours were drawn on (same stems): the label planes take their pixel grid from "
                         "them")
    paired = f"{url}::{grid_of.name}"
    grid = _tiff_plane(unpacker.data(len(chosen)), paired, False)[0][-2:]
    offered: dict[str, int] = {}            # path name -> how many paths, over every SVG of the array
    for k in range(len(chosen)):            # every file's units are checked against the grid on the way
        for path_id, _, _ in _svg_paths(unpacker.data(k), grid, names[k]):
            offered[_name(path_id)] = offered.get(_name(path_id), 0) + 1
    if globs is None or not all(any(fnmatchcase(name, g) for name in offered) for g in globs):
        raise ValueError(f"{url}: params.contours must name the paths that are filled, each a path's id "
                         f"attribute without a trailing ' #<n>' (or a glob over it, '*' for every path), as "
                         f"one string or a list, and each must match a path; got {contours!r}. The "
                         f"{len(chosen)} SVG members have these paths (name: how many): {offered}")
    return _Stack(names, grid, np.dtype(np.uint32),
                  lambda k: _label_plane(unpacker.data(k), grid, globs, names[k]))
