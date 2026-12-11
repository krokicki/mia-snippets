"""One TIFF member of a 7z archive, a grey stack with one page per plane (as ImageJ writes volumes), read by
region without unpacking the archive's members whole.

A 7z archive packs its members into folders, each one compressed stream (a solid archive is one folder for every
member), so no member can be had by range and the archive is staged whole with `io.fetch`. The 7z header is
parsed here, over the standard library's `lzma`. An LZMA2 stream is a row of chunks, each with its sizes in a
short header, and 7-Zip starts a new block with an empty dictionary every few hundred MiB: `open_array` walks
the chunk headers (no unpacking) and keeps where those blocks start, and `read` unpacks from the block start
before the bytes it needs. The TIFF is parsed by tifffile through a seekable view of the member's bytes; the
planes of an uncompressed stack lie one after another, so a region costs the bytes of its rows.
"""
import io as stdio
import lzma
import struct
import threading
import zlib
from bisect import bisect_right
from fnmatch import fnmatchcase
from itertools import product
from pathlib import Path
from typing import BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 29                  # unpacked bytes behind its place that a live stream keeps: a whole 384 MiB block
LIVE = 4                        # streams (arrays) that keep a decoder and those bytes at one time; see _touch
SHOWN = 20                      # member names quoted in an error
TIFF = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
# ImageJ's unit names (the description's `unit=`) in nm; micron also as written with a micro sign or a backslash u
UNITS = {"nm": 1.0, "um": 1e3, "micron": 1e3, "microns": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
         "\\u00B5m": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9, "inch": 2.54e7}
Region = dict[str, int | slice]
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


_LOCK = threading.RLock()       # one read at a time: a stream's decoder and kept bytes are one state
_LIVE: list["_Stream"] = []     # the streams that hold a decoder, the last used last


def _touch(stream: "_Stream") -> None:
    """Mark `stream` as the last used and let go of the decoder and the kept bytes of all but the LIVE last
    used: a decoder holds the folder's dictionary (384 MiB in the example) and a stream up to KEEP bytes, so a
    binding of many arrays would otherwise add them up. A stream let go starts again at its next read."""
    if stream in _LIVE:
        _LIVE.remove(stream)
    _LIVE.append(stream)
    while len(_LIVE) > LIVE:
        _LIVE.pop(0).release()


class _Stream:
    """A folder's unpacked stream, read at any offset. It is unpacked forward from the restart point before
    the bytes asked for, and the last KEEP bytes unpacked are kept: a read ahead goes on from where the last
    one stopped, a read within the kept bytes costs nothing, and only a read behind them, or beyond the next
    restart point, starts a decoder again."""

    def __init__(self, path: Path, folder: _Folder, url: str, upto: int):
        self._folder, self._url = folder, url
        self._starts = _restarts(path, folder, url, upto)
        self._fh = open(path, "rb", buffering=0)
        self._decoder: lzma.LZMADecompressor | None = None
        self._buf = bytearray()     # the unpacked bytes from _base on
        self._base = 0              # offset in the unpacked stream of _buf's first byte
        self._packed = 0            # offset in the archive of the next packed byte to give the decoder

    def release(self) -> None:
        self._decoder, self._buf = None, bytearray()

    def read(self, offset: int, size: int) -> bytes:
        end = offset + size
        if offset < 0 or size < 0 or end > self._folder.size:
            raise ValueError(f"{self._url}: bytes {offset}..{end} are outside the folder's {self._folder.size}")
        short = ValueError(f"{self._url}: the 7z folder at byte {self._folder.offset} ends before byte {end} of "
                           "its unpacked stream")
        with _LOCK:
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
            _touch(self)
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


class _Volume:
    def __init__(self, stream: _Stream, member: _Member, name: str):
        head = stream.read(member.offset, min(8, member.size))
        if head[:4] not in TIFF:
            raise ValueError(f"{name}: not a TIFF file: header={head!r}")
        self._name = name
        self._tif = tifffile.TiffFile(_MemberFile(stream, member, name))
        if len(self._tif.series) != 1:
            raise ValueError(f"{name}: a TIFF of {len(self._tif.series)} image series "
                             f"{[(s.axes, s.shape) for s in self._tif.series[:8]]}; this snippet reads a file "
                             "that is one stack")
        series = self._tif.series[0]
        axes = series.axes.lower()
        if "z" not in axes:             # pages with no named axis (I, Q: a plain multi-page file) are planes
            axes = axes.replace("i", "z", 1) if "i" in axes else axes.replace("q", "z", 1)
        if not set(axes) <= set("czyx") or len(set(axes)) != len(axes) or axes[-2:] != "yx":
            raise ValueError(f"{name}: a TIFF with axes {series.axes} of shape {series.shape}; this snippet reads "
                             "grey stacks, z and c before y and x, with no time axis and no colour samples")
        self.axes, self.shape, self.dtype = axes, tuple(int(n) for n in series.shape), series.dtype.newbyteorder("=")
        self.voxel_size_nm = _voxel_size(self._tif, axes)
        self.access = "plane"           # reaching a plane is the cost (unpacking up to it), not the rows read
        self._stored = series.dtype.newbyteorder(self._tif.byteorder)
        self._planes = int(np.prod(self.shape[:-2], dtype=np.int64))
        self._row = self.shape[-1] * self.dtype.itemsize
        # planes that lie one after another, uncompressed, are read by offset; else each page is decoded whole
        self._data = series.dataoffset
        if self._data is None:
            self._pages = series.pages
            if len(self._pages) != self._planes or any(p is None for p in self._pages):
                raise ValueError(f"{name}: {len(self._pages)} pages for the {self._planes} planes of shape "
                                 f"{self.shape}, and the planes are not stored one after another")
        elif self._data + self._planes * self.shape[-2] * self._row > member.size:
            raise ValueError(f"{name}: the file's {member.size} bytes end before the {self._planes} planes of "
                             f"{self.shape[-2] * self._row} bytes that start at byte {self._data}")
        self._at = member.offset
        self._stream = stream
        self._last: tuple[int, np.ndarray] | None = None    # the last page decoded whole

    def _rows(self, k: int, y0: int, y1: int) -> np.ndarray:
        """Rows y0..y1 of plane k (counted through the axes before y and x, the last fastest)."""
        if self._data is not None:
            data = self._stream.read(self._at + self._data + (k * self.shape[-2] + y0) * self._row,
                                     (y1 - y0) * self._row)
            return np.frombuffer(data, self._stored).reshape(y1 - y0, self.shape[-1]).astype(self.dtype, copy=False)
        if self._last is None or self._last[0] != k:
            with _LOCK:
                a = np.asarray(self._pages[k].asarray())
            if a.shape != self.shape[-2:]:
                raise ValueError(f"{self._name}: page {k} decodes to shape {a.shape}, not {self.shape[-2:]}")
            self._last = (k, a.astype(self.dtype, copy=False))
        return self._last[1][y0:y1]

    def read(self, region: Region) -> np.ndarray:
        sel = [region.get(a, slice(None)) for a in self.axes]
        rows = range(self.shape[-2])[sel[-2]]       # an int out of range raises IndexError, like numpy
        if isinstance(rows, int):
            lo, hi, inner = rows, rows + 1, 0
        elif not rows:
            lo, hi, inner = 0, 0, slice(None)
        else:                                       # the rows that span the ones asked for, then those of them
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            inner = slice(None) if rows.step == 1 else np.asarray(rows, np.intp) - lo
        lead = [range(n)[s] for s, n in zip(sel[:-2], self.shape[:-2])]
        kept = tuple(len(p) for p in lead if not isinstance(p, int))
        planes = [self._rows(int(np.ravel_multi_index(idx, self.shape[:-2])) if idx else 0, lo, hi)[inner, sel[-1]]
                  for idx in product(*([p] if isinstance(p, int) else p for p in lead))]
        if not planes:
            return np.empty(kept + np.empty((hi - lo, self.shape[-1]), self.dtype)[inner, sel[-1]].shape, self.dtype)
        return np.stack(planes).reshape(kept + planes[0].shape)


def _member(members: list[_Member], pattern: str | None, url: str) -> _Member:
    """The one member whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`);
    without a pattern, the archive's only member. Anything else raises with the names to choose from."""
    if pattern is not None and (not isinstance(pattern, str) or not pattern):
        raise ValueError(f"params.members must be a member's name or a glob over the member names, got {pattern!r}")
    found = members if pattern is None else [m for m in members if fnmatchcase(m.name, pattern)]
    if len(found) == 1:
        return found[0]
    names = [f"{m.name} ({m.size} bytes)" for m in (found or members)[:SHOWN]]
    more = "" if len(found or members) <= SHOWN else f", the first {SHOWN}"
    if pattern is None:
        raise ValueError(f"{url} has {len(members)} members with bytes; params.members must name one{more}: {names}")
    if not found:
        raise ValueError(f"no member of {url} matches params.members {pattern!r}; the archive has {len(members)} "
                         f"members with bytes{more}: {names}")
    raise ValueError(f"params.members {pattern!r} matches {len(found)} members of {url}; this snippet reads one "
                     f"TIFF, name it{more}: {names}")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"urls must be the one plain url of a 7z archive, its member named by params.members "
                         f"(not <url>::<member>, which is a zip member's address), got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range: the whole archive, staged once
    folders, members = _archive(path, url)
    member = _member(members, src.params.get("members"), url)
    stream = _Stream(path, folders[member.folder], url, member.offset + member.size)
    return _Volume(stream, member, f"{url}::{member.name}")
