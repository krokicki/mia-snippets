"""Single-page TIFF images (colour patches, and the masks beside them) that are members of a 7z archive, chosen
by a glob with one `*` and presented as one array: one member per z plane, a colour member's samples as `c`
(`zcyx`), a grey member as `zyx`, and a colour member that is a mask drawn in one colour per class
(`params.colours`) as `zyx` class ids: each pixel the place, in that list, of the colour nearest to it.

What the `*` stands for in a member's name is the member's key (`12` in `patch_12.tiff`). The planes come in the
order of the keys, numbers in them by value, and `params.paired`, the glob of the array this one pairs with,
keeps the members whose key both globs match: plane k of a raw and plane k of its label are the patch and the
mask of one key, whatever the names sort like.

A 7z archive packs its members into folders, each one compressed stream that can only be unpacked from its
first byte (a solid archive is one folder for everything), so no member can be had by range. The archive is
staged whole with `io.fetch`, its header is parsed here (the container, over the standard library's `lzma`),
and a folder is unpacked forward. The arrays of one process share one unpacking of an archive: the members
arrays have chosen are kept in memory as stored (deflated where that saves space), up to KEEP bytes, so a plane
asked for in any order comes from memory.
"""
import io as bytesio
import lzma
import re
import struct
import zlib
from collections import Counter
from pathlib import Path
from typing import Any, BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

OFFERED = 12                    # how many kinds of member names, layouts or colours an error lists
LOOKED = 64                     # how many members the error for `colours` decodes to say which colours they hold
SHARE = 1e-4                    # the part of those members' pixels a colour must hold to be listed

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 5 << 30                  # bytes of the members arrays chose (as held: stored or deflated) kept once unpacked
DEFLATE_FROM = 1 << 16          # a member at least this long is held deflated where its first bytes shrink
DECODED = 256 << 20             # bytes of the planes last decoded that an array keeps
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



class _Layout(NamedTuple):
    """What a member's TIFF header says of its one page."""
    axes: str           # of the page as tifffile names them: YX (grey or palette), YXS or SYX (colour)
    samples: int        # the samples of a pixel: 1 for a grey page
    y: int
    x: int
    dtype: str          # numpy's name of the sample type

    def say(self) -> str:
        colour = f"colour with {self.samples} samples a pixel" if self.axes != "YX" else "grey"
        return f"{self.y}x{self.x} (height x width) {colour}, {self.dtype}"


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(bytesio.BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name}: not a TIFF file: header={data[:8]!r} ({e})") from e


def _layout(data: bytes, name: str) -> _Layout:
    """The member's one page; a file of several pages, or a page of other axes, raises with what it holds."""
    with _tiff(data, name) as tif:
        page = tif.pages[0]
        axes, shape = page.axes, tuple(page.shape)
        if len(tif.pages) != 1 or axes not in ("YX", "YXS", "SYX"):
            raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages, the first of axes {axes} and shape "
                             f"{shape}; this snippet reads files of one page, grey (YX) or colour (YXS, or SYX "
                             "where the samples are stored as separate planes), one file per z plane")
        sizes = dict(zip(axes, shape))
        return _Layout(axes, sizes.get("S", 1), sizes["Y"], sizes["X"], np.dtype(page.dtype).name)


def _decode(data: bytes, lay: _Layout, name: str) -> np.ndarray:
    """The member's page, decoded whole: (samples, Y, X) in native byte order, one sample for a grey page."""
    with _tiff(data, name) as tif:
        a = np.asarray(tif.pages[0].asarray())
    a = a[None] if lay.axes == "YX" else np.moveaxis(a, -1, 0) if lay.axes == "YXS" else a
    if a.shape != (lay.samples, lay.y, lay.x):
        raise ValueError(f"{name}: the page decoded to shape {a.shape}, its header says "
                         f"{(lay.samples, lay.y, lay.x)} (samples, height, width)")
    return np.ascontiguousarray(a, dtype=np.dtype(lay.dtype))


class _Store:
    """One staged archive, shared by the arrays of a process: its folders and members, the TIFF layouts read so
    far, and the bytes of the members that arrays have chosen. A folder is unpacked forward from where the last
    read left it and the chosen members passed on the way are kept (KEEP bytes at most, the oldest dropped
    first), so a member behind that place comes from memory; only one that was dropped, or was not chosen when
    it was passed, starts its folder again."""

    def __init__(self, path: Path, url: str):
        self._path, self.url = path, url
        self.folders, self.members = _archive(path, url)
        self._order: dict[int, list[int]] = {}      # folder -> its members, in stream order
        self._rank: dict[int, int] = {}             # member -> its place in that order
        for k in sorted(range(len(self.members)), key=lambda k: self.members[k].offset):
            order = self._order.setdefault(self.members[k].folder, [])
            self._rank[k] = len(order)
            order.append(k)
        self._wanted: set[int] = set()
        self._passes: dict[int, _Pass] = {}
        self._kept: dict[int, tuple[bytes, bool]] = {}      # member -> its bytes, and whether they are deflated
        self._held = 0
        self._layouts: dict[int, _Layout] = {}

    def name(self, k: int) -> str:
        return f"{self.url}::{self.members[k].name}"

    def place(self, k: int) -> tuple[int, int]:
        """Where member k lies: its folder and its place in the folder's stream."""
        return self.members[k].folder, self._rank[k]

    def want(self, ks: list[int]) -> None:
        """These members are kept when a pass meets them, also on the way to another."""
        self._wanted.update(ks)

    def data(self, k: int) -> bytes:
        """Member k's bytes as the archive stores them, checked against its CRC32 when unpacked."""
        if k in self._kept:
            held, deflated = self._kept[k]
            return zlib.decompress(held) if deflated else held
        self._wanted.add(k)
        folder = self.members[k].folder
        order, run = self._order[folder], self._passes.get(folder)
        if run is None or run.at > self._rank[k]:
            if run is not None:
                run.close()
            run = self._passes[folder] = _Pass(self._path, self.folders[folder], self.url)
        while True:
            j = order[run.at]
            member = self.members[j]
            data = run.take(member.offset, member.size) if j in self._wanted else None
            run.at += 1
            if run.at == len(order):        # nothing lies further in: the file can go
                run.close()
            if data is None:
                continue
            if member.crc is not None and zlib.crc32(data) != member.crc:
                raise ValueError(f"{self.name(j)}: the unpacked member fails the archive's CRC32")
            self._keep(j, data)
            if j == k:
                return data

    def _keep(self, k: int, data: bytes) -> None:
        """Holds a member: deflated where it is long and its first bytes shrink by a quarter (a TIFF stored
        plain; one already compressed is held as it is)."""
        held, deflated = data, False
        if len(data) >= DEFLATE_FROM and len(zlib.compress(data[:DEFLATE_FROM], 1)) < DEFLATE_FROM * 3 // 4:
            held, deflated = zlib.compress(data, 1), True
        if len(held) > KEEP:
            return
        self._kept[k] = (held, deflated)
        self._held += len(held)
        while self._held > KEEP:
            self._held -= len(self._kept.pop(next(iter(self._kept)))[0])

    def layout(self, k: int) -> _Layout:
        if k not in self._layouts:
            self._layouts[k] = _layout(self.data(k), self.name(k))
        return self._layouts[k]


_STORES: dict[tuple[str, int, int], _Store] = {}    # the archive last opened, by staged path, size and mtime


def _store(path: Path, url: str) -> _Store:
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _STORES:
        _STORES.clear()         # the members of one archive at a time are held here
        _STORES[key] = _Store(path, url)
    return _STORES[key]


def _picks(sel: Any, n: int) -> tuple[list[int], bool]:
    """The indices a region names on an axis of length n, and whether it named one (the axis is then dropped)."""
    if isinstance(sel, slice):
        return list(range(n)[sel]), False
    return [range(n)[sel]], True        # IndexError when out of range, like numpy


def _nearest(plane: np.ndarray, colours: np.ndarray) -> np.ndarray:
    """(Y, X) uint8: for each pixel of the (samples, Y, X) plane the place in `colours` of the colour nearest to
    its samples, by the sum of the squared differences; of two as near, the one listed first."""
    wide = plane.astype(np.int64)
    least = ((wide - colours[0][:, None, None]) ** 2).sum(0)
    ids = np.zeros(plane.shape[1:], np.uint8)
    for i in range(1, len(colours)):
        d = ((wide - colours[i][:, None, None]) ** 2).sum(0)
        nearer = d < least
        ids[nearer] = i
        least = np.minimum(least, d)
    return ids


class _Stack:
    """The chosen members, one per z plane in key order: zcyx with a colour member's samples as c, zyx for grey
    members, and zyx class ids for colour members read through `colours`."""

    def __init__(self, store: _Store, ks: list[int], lay: _Layout, colours: np.ndarray | None):
        self._store, self._ks, self._lay, self._colours = store, ks, lay, colours
        colour = lay.axes != "YX" and colours is None
        self.axes = "zcyx" if colour else "zyx"
        self.shape: tuple[int, ...] = (len(ks), *((lay.samples,) if colour else ()), lay.y, lay.x)
        self.dtype = np.dtype(lay.dtype if colours is None else np.uint8)
        self.access = "plane"           # a file per z plane: any region of a plane costs decoding its file
        self.voxel_size_nm = None       # nothing in the files is read as a voxel size
        self._decoded: dict[int, np.ndarray] = {}       # the planes last decoded, the latest last

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        zs, one_z = _picks(region.get("z", slice(None)), len(self._ks))
        if "c" in self.axes:
            cs, one_c = _picks(region.get("c", slice(None)), self._lay.samples)
        else:
            cs, one_c = [0], True
        box = region.get("y", slice(None)), region.get("x", slice(None))
        tail = np.broadcast_to(np.zeros((), self.dtype), (self._lay.y, self._lay.x))[box].shape
        out = np.empty((len(zs), len(cs), *tail), self.dtype)
        for j, z in enumerate(zs):
            plane = self._plane(z)
            for i, c in enumerate(cs):
                out[j, i] = plane[c][box]
        return out[0 if one_z else slice(None), 0 if one_c else slice(None)]

    def _plane(self, z: int) -> np.ndarray:
        """Plane z's file decoded, (samples, Y, X), or (1, Y, X) class ids under `colours`: from the planes
        last decoded, or decoded now and checked against the layout every member had at open."""
        if z in self._decoded:
            self._decoded[z] = self._decoded.pop(z)         # the latest last
            return self._decoded[z]
        k = self._ks[z]
        plane = _decode(self._store.data(k), self._lay, self._store.name(k))
        if self._colours is not None:
            plane = _nearest(plane, self._colours)[None]
        self._decoded[z] = plane
        while len(self._decoded) > 1 and sum(a.nbytes for a in self._decoded.values()) > DECODED:
            del self._decoded[next(iter(self._decoded))]
        return plane


def _offer(members: list[_Member]) -> str:
    """What the archive holds, for an error: its members by folder and extension, with a name of each kind."""
    kinds: Counter[tuple[str, str]] = Counter()
    example: dict[tuple[str, str], str] = {}
    for m in members:
        folder, _, base = m.name.rpartition("/")
        kind = (folder, base.rpartition(".")[2] if "." in base[1:] else "")
        kinds[kind] += 1
        example.setdefault(kind, m.name)
    listed = [f"{n} {'.' + ext if ext else 'without extension'} in {repr(folder + '/') if folder else 'its root'} "
              f"(e.g. {example[folder, ext]!r})" for (folder, ext), n in kinds.most_common(OFFERED)]
    more = f"; and {len(kinds) - OFFERED} more kinds" if len(kinds) > OFFERED else ""
    return f"the archive has {len(members)} members with bytes: " + "; ".join(listed) + more


Key = tuple[Any, ...]           # what the * stood for, cut into text and numbers: ("", 12, "") for "12"


def _chosen(store: _Store, pattern: Any, what: str) -> dict[Key, int]:
    """The members the glob matches, by key: what its one `*` stands for in the member's full name, the runs of
    digits in it as numbers, so that keys sort and compare by value (2 before 10, and 007 is 7)."""
    if not isinstance(pattern, str) or not pattern or pattern.count("*") > 1:
        raise ValueError(f"params.{what} must be a glob over the archive's full member names with one `*` (it "
                         "stands for any text, / too, and is the only wildcard: what it stands for is the "
                         "member's key, by which the planes are ordered and paired), e.g. "
                         f"'folder/patches/patch_*.tiff', or one member's full name; got {pattern!r}; "
                         f"{_offer(store.members)}")
    head, star, end = pattern.partition("*")
    found: dict[Key, int] = {}
    for k, m in enumerate(store.members):
        name = m.name
        if not star and name != pattern:
            continue
        if star and not (len(name) >= len(head) + len(end) and name.startswith(head) and name.endswith(end)):
            continue
        text = name[len(head):len(name) - len(end)] if star else ""
        key = tuple(int(part) if i % 2 else part for i, part in enumerate(re.split(r"([0-9]+)", text)))
        if key in found:
            raise ValueError(f"{store.url}: params.{what} {pattern!r} matches two members of one key, "
                             f"{store.members[found[key]].name!r} and {name!r}")
        found[key] = k
    if not found:
        raise ValueError(f"no member of {store.url} matches params.{what} {pattern!r}; {_offer(store.members)}")
    return found


def _some(store: _Store, ks: list[int]) -> str:
    names = [repr(store.members[k].name) for k in ks[:3]]
    return ", ".join(names) + (f" and {len(ks) - 3} more" if len(ks) > 3 else "")


def _palette(store: _Store, ks: list[int], lay: _Layout) -> str:
    """Which colours the members hold, for an error: of up to LOOKED members spread evenly through the array,
    decoded, the colours that hold at least SHARE of the pixels. A colour here is a bin of 64 values a sample
    (0-31, 32-95, 96-159, 160-223, 224-255), stated as the mean of the pixels in it, so that the values a lossy
    compression scatters around a drawn colour count as that colour."""
    looked = ks[::-(-len(ks) // LOOKED)]
    pixels: Counter[int] = Counter()
    files: Counter[int] = Counter()
    sums: dict[int, np.ndarray] = {}
    for k in looked:
        flat = _decode(store.data(k), lay, store.name(k)).reshape(lay.samples, -1).astype(np.int64)
        code = np.zeros(flat.shape[1], np.int64)
        for s in range(lay.samples):
            code = code * 5 + (flat[s] + 32) // 64
        present, first, counts = np.unique(code, return_index=True, return_counts=True)
        for c, n in zip(present.tolist(), counts.tolist()):
            pixels[c] += n
            files[c] += 1
            sums[c] = sums.get(c, 0) + flat[:, code == c].sum(1)
    total = sum(pixels.values())
    listed = [c for c, n in pixels.most_common() if n >= SHARE * total]
    each = [f"{np.rint(sums[c] / pixels[c]).astype(int).tolist()} is {pixels[c] / total:.2%} of the pixels and in "
            f"{files[c]} of the files" for c in listed[:OFFERED]]
    rest = len(pixels) - len(each)
    return (f"of the {len(ks)} members, {len(looked)} spread evenly through the array were decoded ({lay.say()}; "
            f"the first is {store.name(looked[0])}) and hold these colours, the samples of a pixel within 32 of "
            f"each other counted as one colour and stated as its mean: {'; '.join(each)}"
            + (f"; and {rest} more colours, each under {SHARE:.2%} of the pixels or beyond the {OFFERED} listed "
               "(pixels between two colours, where an edge is blurred)" if rest else ""))


def open_array(src: Source, io: IO) -> Array:
    unpaired, given = src.params.get("skip_unpaired", False), src.params.get("colours")
    if not isinstance(unpaired, bool):
        raise ValueError(f"params.skip_unpaired must be true or false, got {unpaired!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"urls must be the one plain url of a 7z archive, its members named by params.members "
                         f"(not <url>::<member>, which is a zip member's address), got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range: the whole archive, staged once
    store = _store(path, url)
    pattern, partner = src.params.get("members"), src.params.get("paired")
    own = _chosen(store, pattern, "members")
    keys, wanted = sorted(own), list(own.values())
    if partner is not None:
        other = _chosen(store, partner, "paired")
        if set(own.values()) & set(other.values()):
            raise ValueError(f"{url}: params.paired {partner!r} matches members that params.members {pattern!r} "
                             "matches too; it is the glob of the other array of the pair (the label's for a raw, "
                             "the raw's for a label)")
        alone = [own[key] for key in keys if key not in other]
        missing = [other[key] for key in sorted(other) if key not in own]
        if (alone or missing) and not unpaired:
            raise ValueError(
                f"{url}: params.members {pattern!r} matches {len(own)} members and params.paired {partner!r} "
                f"{len(other)}, of which {len(own) - len(alone)} have a key (what the * stands for) in both; "
                f"{len(alone)} of members have no partner" + (f" ({_some(store, alone)})" if alone else "")
                + f" and {len(missing)} of paired have none" + (f" ({_some(store, missing)})" if missing else "")
                + ". skip_unpaired: true leaves those out of both arrays")
        keys = [key for key in keys if key in other]
        if not keys:
            raise ValueError(f"{url}: no member that params.members {pattern!r} matches has the key of one that "
                             f"params.paired {partner!r} matches (e.g. {_some(store, alone)} and "
                             f"{_some(store, missing)})")
        wanted += [other[key] for key in keys]      # the partner's members are kept by the pass that meets them
    elif unpaired:
        raise ValueError("params.skip_unpaired leaves out the members without a partner under params.paired, "
                         "which is not given")
    ks = [own[key] for key in keys]
    for folder in sorted({store.members[k].folder for k in wanted}):
        _decoder(store.folders[folder], url)      # a folder this reader cannot unpack is refused here
    store.want(wanted)
    layouts = {k: store.layout(k) for k in sorted(ks, key=store.place)}     # every header, in one pass forward
    forms = Counter(layouts[k] for k in ks)
    if len(forms) > 1:
        example: dict[_Layout, str] = {}
        for k in ks:
            example.setdefault(layouts[k], store.members[k].name)
        each = [f"{n} of {lay.say()} (e.g. {example[lay]!r})" for lay, n in forms.most_common(OFFERED)]
        raise ValueError(f"{url}: the {len(ks)} members that params.members {pattern!r} chooses are not of one "
                         f"kind: {'; '.join(each)}; an array's planes have one height, width, number of samples "
                         "and dtype, so narrow the glob to one kind")
    lay = layouts[ks[0]]
    if given is None:
        return _Stack(store, ks, lay, None)
    if lay.axes == "YX" or lay.dtype != "uint8" or lay.samples > 4:
        raise ValueError(f"params.colours reads colour TIFFs of 8 bits a sample and up to 4 samples a pixel as "
                         f"class ids; the {len(ks)} members that params.members {pattern!r} chooses are "
                         f"{lay.say()}. Leave it out: grey files are read as zyx with their own values")
    whole = isinstance(given, list) and all(
        isinstance(colour, list) and len(colour) == lay.samples
        and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in colour) for colour in given)
    if not whole or not 2 <= len(given) <= 256 or len({tuple(colour) for colour in given}) != len(given):
        raise ValueError(f"params.colours must list the colour of each class, each once, as {lay.samples} whole "
                         f"numbers from 0 to 255 (e.g. [[0, 0, 0], [255, 0, 0]]), 2 to 256 of them: a pixel's "
                         f"value is the place in the list (0 for the first, the background) of the colour "
                         f"nearest to it; got {given!r}. {_palette(store, ks, lay)}")
    return _Stack(store, ks, lay, np.array(given, np.int64))
