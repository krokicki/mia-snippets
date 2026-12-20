"""Grey single-page TIFF members of a 7z archive that is itself a member of a zip: the url is
`<zip url>::<7z member>`, the TIFFs are chosen by a glob over their names in the 7z (`params.members`), and each
is one z plane of the array (`zyx`).

A raw and its label are paired by member name, not by position: each takes the other's glob as `params.pairs`,
and a member belongs with the member of the other glob in which the wildcards stand for the same text
(`950 Pa/image/img (1).tif` with `950 Pa/mask/img (1).tif` under `*/image/*.tif` and `*/mask/*.tif`). The planes
are the pairs in the order of that text, the same in both arrays. A member without its counterpart, or a pair
whose two images differ in height or width, makes open fail and names them.

Members of one array need not have one height and width. Where they differ, every plane is a canvas of
`params.canvas` with the member's pixels unchanged in its centre and `params.fill` (0 unless given) around them,
and `skip_larger` and `skip_fitting` leave members to another array by their size. The TIFF header of every
chosen member is read at open, so the sizes are known there and the errors state them.

A 7z archive packs its members into folders, each one compressed stream that can only be unpacked from its
first byte (a solid archive is one folder for everything), so no member can be had by range. The archive is
staged whole with `io.fetch` (the harness takes it out of the zip), its header is parsed here (the container,
over the standard library's `lzma`), and a folder is unpacked forward to the member that is asked for. The arrays
of one job share one unpacking of an archive: the members they have asked for are kept as stored, up to KEEP
bytes over all the archives a job has open.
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

LADDER = tuple(1 << n for n in range(5, 14))    # the square sizes an error counts the fitting members of
OFFERED = 12                    # how many kinds of member names an error lists
SIZES = 24                      # how many different sizes an error lists with their numbers of members
NAMED = 8                       # how many members an error names one by one

SIGNATURE = b"7z\xbc\xaf\x27\x1c"
START = 32                      # the signature header's length; the header's offset counts from its end
HEADER_MAX = 1 << 28            # the largest header (packed or unpacked) this reader takes into memory
NESTED = 4                      # a header is looked for this many times: plain, or packed up to 3 times over
PIECE = 1 << 20                 # bytes read from the archive, and at most unpacked, at a time
KEEP = 1 << 30                  # bytes of the members arrays asked for (as stored: TIFF files) kept once unpacked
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
    """What a member's TIFF header says of its one image."""
    y: int
    x: int
    dtype: np.dtype


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(bytesio.BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name}: not a TIFF file: header={data[:8]!r} ({e})") from e


def _layout(data: bytes, name: str) -> _Layout:
    """The member's image as one grey page; anything else raises with what the file holds."""
    with _tiff(data, name) as tif:
        series, pages = tif.series, len(tif.pages)
        axes = [s.axes for s in series]
        if len(series) != 1 or pages != 1 or axes[0] != "YX":
            shapes = [tuple(s.shape) for s in series]
            raise ValueError(f"{name}: a TIFF of {pages} pages in {len(series)} images (series) of axes {axes} and "
                             f"shapes {shapes}; this snippet reads files of one grey page (Y, X), one file for "
                             "each z plane, not stacks, colour pages or files of several images")
        return _Layout(series[0].shape[0], series[0].shape[1], np.dtype(series[0].dtype).newbyteorder("="))


def _page(data: bytes, lay: _Layout, name: str) -> np.ndarray:
    """The member's one page, decoded: (Y, X) in native byte order."""
    with _tiff(data, name) as tif:
        a = np.asarray(tif.pages[0].asarray())
    if a.shape != (lay.y, lay.x):
        raise ValueError(f"{name}: the page decoded to shape {a.shape}, the image is {(lay.y, lay.x)}")
    return a.astype(lay.dtype, copy=False)


class _Store:
    """One staged archive, shared by the arrays of a job: its folders and members, the TIFF layouts read so far,
    and the stored bytes of the members that arrays have asked for. A folder is unpacked forward from where the
    last read left it and the wanted members passed on the way are kept, so a member behind that place comes
    from memory; only one that was dropped, or was not wanted when it was passed, starts its folder again."""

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
        self._kept: dict[int, bytes] = {}
        self.held = 0                               # bytes of the members kept
        self._layouts: dict[int, _Layout] = {}

    def name(self, k: int) -> str:
        return f"{self.url}::{self.members[k].name}"

    def want(self, ks: list[int]) -> None:
        """These members are kept when a pass meets them, also on the way to another."""
        self._wanted.update(ks)

    def drop(self, keep: int | None = None) -> None:
        """Let go of the member kept longest, other than `keep`."""
        k = next((k for k in self._kept if k != keep), None)
        if k is not None:
            self.held -= len(self._kept.pop(k))

    def data(self, k: int) -> bytes:
        """Member k's bytes as the archive stores them, checked against its CRC32."""
        if k in self._kept:
            return self._kept[k]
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
            if len(data) <= KEEP:
                self._kept[j] = data
                self.held += len(data)
                _trim(self, j)
            if j == k:
                return data

    def layout(self, k: int) -> _Layout:
        if k not in self._layouts:
            self._layouts[k] = _layout(self.data(k), self.name(k))
        return self._layouts[k]


_STORES: dict[tuple[str, int, int], _Store] = {}    # the archives opened in this job, by staged path, size and mtime


def _store(path: Path, url: str) -> _Store:
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _STORES:
        for old in [k for k in _STORES if k[0] == key[0]]:      # the same path with other bytes: its store is stale
            del _STORES[old]
        _STORES[key] = _Store(path, url)
    return _STORES[key]


def _trim(using: _Store, k: int) -> None:
    """Hold at most KEEP bytes of members over all the archives: those of the other archives go first, in the
    order the archives were opened, then the oldest of the archive in use, never the member just unpacked."""
    for store in [s for s in _STORES.values() if s is not using] + [using]:
        while store.held and sum(s.held for s in _STORES.values()) > KEEP:
            before = store.held
            store.drop(k if store is using else None)
            if store.held == before:
                break


def _picks(sel: Any, n: int) -> tuple[list[int], bool]:
    """The indices a region names on an axis of length n, and whether it named one (the axis is then dropped)."""
    if isinstance(sel, slice):
        return list(range(n)[sel]), False
    return [range(n)[sel]], True        # IndexError when out of range, like numpy


class _Stack:
    """The chosen members, one z plane each, on the canvas."""

    def __init__(self, store: _Store, ks: list[int], canvas: tuple[int, int], fill: int):
        self._store, self._ks, self._canvas, self._fill = store, ks, canvas, fill
        self.dtype = store.layout(ks[0]).dtype
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (len(ks), *canvas)
        self.access = "plane"           # one file per z plane, and any region of it costs unpacking the file
        self.voxel_size_nm = None       # nothing in the files is read as a voxel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        zs, one_z = _picks(region.get("z", slice(None)), len(self._ks))
        box = region.get("y", slice(None)), region.get("x", slice(None))
        height, width = self._canvas
        tail = np.broadcast_to(np.zeros((), self.dtype), self._canvas)[box].shape
        out = np.zeros((len(zs), *tail), self.dtype)
        for j, z in enumerate(zs):
            k = self._ks[z]
            lay = self._store.layout(k)
            plane = _page(self._store.data(k), lay, self._store.name(k))
            if (lay.y, lay.x) != self._canvas:      # the member in the centre of its plane, fill around it
                top, left = (height - lay.y) // 2, (width - lay.x) // 2
                page, plane = plane, np.full(self._canvas, self._fill, self.dtype)
                plane[top:top + lay.y, left:left + lay.x] = page
            out[j] = plane[box]
        return out[0] if one_z else out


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


def _regex(glob: str) -> tuple[str, int]:
    """A glob (fnmatch syntax) as a regular expression in which every wildcard (`*`, `?`, `[...]`) is a group,
    and the number of its groups."""
    out: list[str] = []
    groups, i = 0, 0
    while i < len(glob):
        ch = glob[i]
        i += 1
        if ch == "*":
            if not out or out[-1] != "(.*)":        # a run of * is one
                out.append("(.*)")
                groups += 1
        elif ch == "?":
            out.append("(.)")
            groups += 1
        elif ch == "[":
            negate = glob[i:i + 1] == "!"
            first = i + negate
            close = glob.find("]", first + 1)       # a ] that comes first in the set is one of its characters
            if close < 0:
                out.append(re.escape(ch))           # no closing bracket: a plain [
                continue
            body, i = glob[first:close], close + 1
            chars = "".join("-" if c == "-" and 0 < at < len(body) - 1 else re.escape(c)
                            for at, c in enumerate(body))
            out.append(f"([{'^' if negate else ''}{chars}])")
            groups += 1
        else:
            out.append(re.escape(ch))
    return "".join(out), groups


def _keys(store: _Store, pattern: Any, what: str) -> dict[tuple[str, ...], int]:
    """The members whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`): the
    text its wildcards stand for in each name -> the member's index in the archive."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{what} must be a glob over the member names in the 7z archive (fnmatch syntax, "
                         f"* also crosses /) or one member's full name, got {pattern!r}; {_offer(store.members)}")
    regex, _ = _regex(pattern)
    found: dict[tuple[str, ...], int] = {}
    names: set[str] = set()
    try:
        for k, m in enumerate(store.members):
            match = re.fullmatch(regex, m.name, re.DOTALL)
            if match is None:
                continue
            if m.name in names:
                raise ValueError(f"{store.url}: params.{what} {pattern!r} matches two members of one name, "
                                 f"{m.name!r}")
            names.add(m.name)
            found[match.groups()] = k
    except re.error as e:
        raise ValueError(f"params.{what} {pattern!r} is not a glob this reader takes ({e}): a set [...] lists "
                         "characters and ranges from a lower to a higher one") from e
    if not found:
        raise ValueError(f"no member of {store.url} matches params.{what} {pattern!r}; {_offer(store.members)}")
    return found


def _chosen(store: _Store, members: Any, pairs: Any) -> tuple[list[int], list[int]]:
    """The array's members and, with `pairs`, the counterpart of each: both in the order of the text the glob's
    wildcards stand for, which is what a member and its counterpart share."""
    mine = _keys(store, members, "members")
    if pairs is None:
        return [mine[key] for key in sorted(mine)], []
    theirs = _keys(store, pairs, "pairs")
    mine_n, theirs_n = _regex(members)[1], _regex(pairs)[1]
    if mine_n != theirs_n:
        raise ValueError(f"params.members {members!r} has {mine_n} wildcards and params.pairs {pairs!r} "
                         f"{theirs_n}: a member is paired with the member of the other glob in which the "
                         "wildcards stand for the same text, so the two globs differ in their fixed text only "
                         "('*/image/*.tif' and '*/mask/*.tif')")
    both = sorted(store.members[k].name for k in set(mine.values()) & set(theirs.values()))
    if both:
        raise ValueError(f"params.members {members!r} and params.pairs {pairs!r} both match {len(both)} members "
                         f"(e.g. {both[0]!r}); they choose the two arrays of a raw and its label, which share "
                         f"no member; {_offer(store.members)}")
    alone = [(what, pattern, sorted(store.members[a[key]].name for key in set(a) - set(b)))
             for what, pattern, a, b in (("members", members, mine, theirs), ("pairs", pairs, theirs, mine))]
    if any(names for _, _, names in alone):
        said = [f"{len(names)} of the {len(a)} that params.{what} {pattern!r} matches "
                f"({', '.join(map(repr, names[:NAMED]))}{', ...' if len(names) > NAMED else ''})"
                for (what, pattern, names), a in zip(alone, (mine, theirs)) if names]
        raise ValueError(f"{store.url}: members without a counterpart of the same name under the other glob: "
                         f"{'; and '.join(said)}. A raw plane and its label are paired by the text the wildcards "
                         "stand for, so every member needs its counterpart: narrow both globs to the members "
                         f"that have one; {_offer(store.members)}")
    keys = sorted(mine)
    return [mine[key] for key in keys], [theirs[key] for key in keys]


def _sizes(layouts: list[_Layout]) -> str:
    """The heights and widths of the members, for an error: each size with its number of members, their range,
    and how many fit each square size."""
    ys, xs = [lay.y for lay in layouts], [lay.x for lay in layouts]
    each = Counter((lay.y, lay.x) for lay in layouts)
    listed = [f"{n} of {y}x{x}" for (y, x), n in sorted(each.items())[:SIZES]]
    more = f", and {len(each) - SIZES} more sizes" if len(each) > SIZES else ""
    fits = [(n, sum(lay.y <= n and lay.x <= n for lay in layouts)) for n in LADDER]
    shown = [f"{k} fit {n}x{n}" for (n, k), (_, before) in zip(fits, [(0, 0)] + fits) if k and before < len(layouts)]
    return (f"the {len(layouts)} members are {min(ys)} to {max(ys)} pixels high and {min(xs)} to {max(xs)} wide "
            f"(height x width, {len(each)} sizes: {', '.join(listed)}{more}; {', '.join(shown)})")


def _pair(value: Any, what: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        raise ValueError(f"params.{what} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _staged(urls: list[str], io: IO) -> tuple[Path, str]:
    """The 7z archive, staged whole: no member of a 7z folder can be had by range."""
    url = urls[0] if len(urls) == 1 else ""
    path = url.find("/", url.find("://") + 3)       # as `io` splits: "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    outer, inner = (url, "") if at < 0 else (url[:at], url[at + 2:])
    if not url or "::" in inner or any(c in inner for c in "*?["):
        raise ValueError(f"urls must be the one url of a 7z archive, '<zip url>::<the 7z member's full name>' for "
                         f"an archive that is a member of a zip (or the plain url of a 7z file); the TIFFs in it "
                         f"are named by params.members, never in the url, and an array reads one archive; got "
                         f"{list(urls)}")
    try:
        return io.fetch(url), url
    except KeyError:
        if not inner:
            raise
        names = [n for n in io.list(outer) if not n.endswith("/")]
        shown = ", ".join(map(repr, names[:4 * OFFERED])) + (", ..." if len(names) > 4 * OFFERED else "")
        raise ValueError(f"{outer} has no member {inner!r}; its {len(names)} files are: {shown}") from None


def open_array(src: Source, io: IO) -> Array:
    canvas, fitting = _pair(src.params.get("canvas"), "canvas"), _pair(src.params.get("skip_fitting"), "skip_fitting")
    larger = src.params.get("skip_larger", False)
    if not isinstance(larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {larger!r}")
    if canvas is None and (larger or fitting is not None):
        raise ValueError("params.skip_larger and params.skip_fitting leave members out by their size against "
                         "params.canvas, which is not given")
    path, url = _staged(list(src.urls), io)
    store = _store(path, url)
    pattern = src.params.get("members")
    found, partners = _chosen(store, pattern, src.params.get("pairs"))
    for folder in sorted({store.members[k].folder for k in found + partners}):
        _decoder(store.folders[folder], url)        # a folder this reader cannot unpack is refused here
    store.want(found + partners)
    layouts = [store.layout(k) for k in found]      # every member's header: one pass over the folders
    differ = [(k, lay, p, store.layout(p)) for k, lay, p in zip(found, layouts, partners)
              if (lay.y, lay.x) != (store.layout(p).y, store.layout(p).x)]
    if differ:
        said = [f"{store.members[k].name!r} is {a.y}x{a.x} and {store.members[p].name!r} {b.y}x{b.x}"
                for k, a, p, b in differ[:NAMED]]
        raise ValueError(f"{url}: {len(differ)} of the {len(found)} pairs differ in height or width, so the two "
                         f"are not one grid: {'; '.join(said)}{'; ...' if len(differ) > NAMED else ''}. Narrow "
                         "both globs to the pairs of one size each")
    dtypes = Counter(lay.dtype.name for lay in layouts)
    if len(dtypes) > 1:
        example: dict[str, str] = {}
        for k, lay in zip(found, layouts):
            example.setdefault(lay.dtype.name, store.members[k].name)
        each = [f"{n} of {dtype} (e.g. {example[dtype]!r})" for dtype, n in dtypes.most_common(OFFERED)]
        raise ValueError(f"{url}: the members that params.members {pattern!r} matches are not of one dtype: "
                         f"{'; '.join(each)}; narrow the glob (and params.pairs with it) to one")
    if canvas is None:
        if len({(lay.y, lay.x) for lay in layouts}) > 1:
            raise ValueError(f"{url}: {_sizes(layouts)}, so params.canvas [height, width] must give the size of "
                             "every plane: a member sits unchanged in the centre of its plane, params.fill (0) "
                             "around it. skip_larger and skip_fitting leave members to another array by their size")
        canvas = (layouts[0].y, layouts[0].x)
    kept = [i for i, lay in enumerate(layouts) if fitting is None or lay.y > fitting[0] or lay.x > fitting[1]]
    over = [i for i in kept if layouts[i].y > canvas[0] or layouts[i].x > canvas[1]]
    if over and not larger:
        raise ValueError(f"{store.name(found[over[0]])} is {layouts[over[0]].y}x{layouts[over[0]].x}, larger than "
                         f"params.canvas {list(canvas)}, as are {len(over) - 1} more: {_sizes(layouts)}. Give a "
                         "canvas that holds every member, or skip_larger: true to leave the larger ones out")
    kept = [i for i in kept if i not in set(over)]
    if not kept:
        raise ValueError(f"{url}: params.canvas {list(canvas)}, skip_larger and skip_fitting "
                         f"{src.params.get('skip_fitting')!r} leave no member: {_sizes(layouts)}")
    fill, dtype = src.params.get("fill", 0), layouts[0].dtype
    top = int(np.iinfo(dtype).max) if dtype.kind in "iu" else None
    if not isinstance(fill, int) or isinstance(fill, bool) or fill < 0 or (top is not None and fill > top):
        raise ValueError(f"params.fill must be a whole number from 0{'' if top is None else f' to {top}'}, the "
                         f"value of a plane outside its member ({dtype.name} files), got {fill!r}")
    return _Stack(store, [found[i] for i in kept], canvas, fill)
