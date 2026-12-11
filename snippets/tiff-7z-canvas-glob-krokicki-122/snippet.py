"""Grey TIFF stacks (TIFF, BigTIFF or OME-TIFF members whose pages run along C and Z) of a 7z archive, the
members chosen by a glob over their names and presented as one array: the channels `channels` names as `c`, and
every Z plane of every member, member after member in name order, as `z`.

Members of one array need not have one height and width. Where they differ, every plane is a canvas of
`params.canvas` with the member's pixels unchanged in its centre and `params.fill` (0 unless given) around them,
and `skip_larger` and
`skip_fitting` leave members to another array by their size. The TIFF header of every member the glob matches is
read at open, so the sizes are known there and the errors state them.

A 7z archive packs its members into folders, each one compressed stream that can only be unpacked from its
first byte (a solid archive is one folder for everything), so no member can be had by range. The archive is
staged whole with `io.fetch`, its header is parsed here (the container, over the standard library's `lzma`),
and a folder is unpacked forward to the member that is asked for. The arrays of one job share one unpacking of
an archive: the members they have asked for are kept as stored, up to KEEP bytes.
"""
import io as bytesio
import lzma
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, BinaryIO, Iterator, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

LADDER = tuple(1 << n for n in range(5, 14))    # the square sizes an error counts the fitting members of
OFFERED = 12                    # how many kinds of member names, or channels, an error lists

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
    lead: tuple[tuple[str, int], ...]   # the axes its pages run along with their lengths, outermost first
    c: int
    z: int
    y: int
    x: int
    dtype: np.dtype


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(bytesio.BytesIO(data))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name}: not a TIFF file: header={data[:8]!r} ({e})") from e


def _layout(tif: tifffile.TiffFile, name: str) -> _Layout:
    """The member's image as channels x planes of grey pages; anything else raises with what the file holds."""
    if len(tif.series) != 1:
        raise ValueError(f"{name}: a TIFF of {len(tif.series)} images (series); this snippet reads files of one")
    series = tif.series[0]
    axes, shape, page = series.axes, tuple(series.shape), tuple(series.keyframe.shape)
    lead = tuple((a, n) for a, n in zip(axes[:-2], shape[:-2]) if a in "CZ" or n > 1)
    letters = [a for a, _ in lead]
    pages = 1
    for _, n in lead:
        pages *= n
    if (axes[-2:] != "YX" or set(letters) - set("CZ") or len(set(letters)) != len(letters)
            or len(series.pages) != pages or page != shape[-2:]):
        raise ValueError(f"{name}: a TIFF image of axes {axes} and shape {shape} in {len(series.pages)} pages of "
                         f"shape {page}; this snippet reads grey pages (Y, X) that run along C and Z, one page for "
                         "each channel and plane, not colour pages, time series or pages of unnamed axes")
    sizes = dict(lead)
    return _Layout(lead, sizes.get("C", 1), sizes.get("Z", 1), shape[-2], shape[-1],
                   np.dtype(series.dtype).newbyteorder("="))


def _page(tif: tifffile.TiffFile, lay: _Layout, c: int, z: int, name: str) -> np.ndarray:
    """The one page of channel c and plane z, decoded: (Y, X) in native byte order."""
    at, i = {"C": c, "Z": z}, 0
    for letter, n in lay.lead:
        i = i * n + at[letter]
    page = tif.series[0].pages[i]
    if page is None:
        raise ValueError(f"{name}: the TIFF has no page for channel {c}, plane {z}")
    a = np.asarray(page.asarray())
    if a.shape != (lay.y, lay.x):
        raise ValueError(f"{name}: the page of channel {c}, plane {z} decoded to shape {a.shape}, the image is "
                         f"{(lay.y, lay.x)}")
    return a.astype(lay.dtype, copy=False)


class _Store:
    """One staged archive, shared by the arrays of a job: its folders and members, the TIFF layouts read so far,
    and the stored bytes of the members that arrays have asked for. A folder is unpacked forward from where the
    last read left it and the wanted members passed on the way are kept (KEEP bytes at most, the oldest dropped
    first), so a member behind that place comes from memory; only one that was dropped, or was not wanted when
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
        self._kept: dict[int, bytes] = {}
        self._held = 0
        self._layouts: dict[int, _Layout] = {}

    def name(self, k: int) -> str:
        return f"{self.url}::{self.members[k].name}"

    def want(self, ks: list[int]) -> None:
        """These members are kept when a pass meets them, also on the way to another."""
        self._wanted.update(ks)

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
                self._held += len(data)
                while self._held > KEEP:
                    self._held -= len(self._kept.pop(next(iter(self._kept))))
            if j == k:
                return data

    def layout(self, k: int) -> _Layout:
        if k not in self._layouts:
            with _tiff(self.data(k), self.name(k)) as tif:
                self._layouts[k] = _layout(tif, self.name(k))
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


class _Stack:
    """The chosen channels of the chosen members: z plane m * Z + p is plane p of member m, on the canvas."""

    def __init__(self, store: _Store, ks: list[int], channels: list[int], canvas: tuple[int, int], fill: int):
        self._store, self._ks, self._channels, self._canvas, self._fill = store, ks, channels, canvas, fill
        first = store.layout(ks[0])
        self._planes = first.z
        self.dtype = first.dtype
        self.axes = ("c" if len(channels) > 1 else "") + "zyx"
        self.shape: tuple[int, ...] = ((len(channels),) if len(channels) > 1 else ()) + (len(ks) * first.z, *canvas)
        self.access = "plane"           # a page is one channel of one plane, and any region of it costs the page
        self.voxel_size_nm = None       # nothing in the files is read as a voxel size
        self._open: tuple[int, tifffile.TiffFile] | None = None     # the member last read from, parsed

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        cs, one_c = _picks(region.get("c", slice(None)), len(self._channels)) if "c" in self.axes else ([0], True)
        zs, one_z = _picks(region.get("z", slice(None)), self.shape[-3])
        box = region.get("y", slice(None)), region.get("x", slice(None))
        height, width = self._canvas
        tail = np.broadcast_to(np.zeros((), self.dtype), self._canvas)[box].shape
        out = np.zeros((len(cs), len(zs), *tail), self.dtype)
        for j, z in enumerate(zs):
            m, p = divmod(z, self._planes)
            lay = self._store.layout(self._ks[m])
            top, left = (height - lay.y) // 2, (width - lay.x) // 2
            for i, c in enumerate(cs):
                plane = self._page(m, self._channels[c], p)
                if (lay.y, lay.x) != self._canvas:      # the member in the centre of its plane, fill around it
                    page, plane = plane, np.full(self._canvas, self._fill, self.dtype)
                    plane[top:top + lay.y, left:left + lay.x] = page
                out[i, j] = plane[box]
        return out[0 if one_c else slice(None), 0 if one_z else slice(None)]

    def _page(self, m: int, c: int, p: int) -> np.ndarray:
        k = self._ks[m]
        if self._open is None or self._open[0] != k:
            if self._open is not None:
                self._open[1].close()
            self._open = (k, _tiff(self._store.data(k), self._store.name(k)))
        return _page(self._open[1], self._store.layout(k), c, p, self._store.name(k))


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


def _matching(store: _Store, pattern: Any) -> list[int]:
    """The members whose full name matches the glob (fnmatch syntax, case-sensitive, `*` also crosses `/`),
    sorted by name, as their indices in the archive."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.members must be a glob over the archive's member names (fnmatch syntax, * also "
                         f"crosses /) or one member's full name, got {pattern!r}; {_offer(store.members)}")
    found = sorted((k for k, m in enumerate(store.members) if fnmatchcase(m.name, pattern)),
                   key=lambda k: store.members[k].name)
    if not found:
        raise ValueError(f"no member of {store.url} matches params.members {pattern!r}; {_offer(store.members)}")
    if len({store.members[k].name for k in found}) != len(found):
        raise ValueError(f"{store.url}: params.members {pattern!r} matches two members of one name")
    return found


def _sizes(layouts: list[_Layout]) -> str:
    """The heights and widths of the members, for an error: their range and how many fit each square size."""
    ys, xs = [lay.y for lay in layouts], [lay.x for lay in layouts]
    fits = [(n, sum(lay.y <= n and lay.x <= n for lay in layouts)) for n in LADDER]
    shown = [f"{k} fit {n}x{n}" for (n, k), (_, before) in zip(fits, [(0, 0)] + fits) if k and before < len(layouts)]
    return (f"the {len(layouts)} members are {min(ys)} to {max(ys)} pixels high and {min(xs)} to {max(xs)} wide "
            f"(height x width, {len({(lay.y, lay.x) for lay in layouts})} sizes; {', '.join(shown)})")


def _values(store: _Store, k: int) -> str:
    """What each channel of member k holds, for an error: the range of its values and how many there are."""
    lay, name, parts = store.layout(k), store.name(k), []
    with _tiff(store.data(k), name) as tif:
        for c in range(min(lay.c, OFFERED)):
            planes = np.stack([_page(tif, lay, c, z, name) for z in range(lay.z)])
            values = np.unique(planes)
            edge = np.median(np.concatenate([planes[:, [0, -1]].ravel(), planes[:, :, [0, -1]].ravel()]))
            parts.append(f"channel {c} values {values[0]}..{values[-1]} ({len(values)} distinct, median of the "
                         f"outermost rows and columns {edge:g})")
    more = f"; and {lay.c - OFFERED} more channels" if lay.c > OFFERED else ""
    return f"{name} has {lay.c} channels, {lay.z} planes, {lay.dtype.name}: " + "; ".join(parts) + more


def _pair(value: Any, what: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        raise ValueError(f"params.{what} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def open_array(src: Source, io: IO) -> Array:
    canvas, fitting = _pair(src.params.get("canvas"), "canvas"), _pair(src.params.get("skip_fitting"), "skip_fitting")
    larger = src.params.get("skip_larger", False)
    if not isinstance(larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {larger!r}")
    if canvas is None and (larger or fitting is not None):
        raise ValueError("params.skip_larger and params.skip_fitting leave members out by their size against "
                         "params.canvas, which is not given")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1].partition("/")[2]:
        raise ValueError(f"urls must be the one plain url of a 7z archive, its members named by params.members "
                         f"(not <url>::<member>, which is a zip member's address), got {list(src.urls)}")
    url = src.urls[0]
    path = io.fetch(url)        # no member of a 7z folder can be had by range: the whole archive, staged once
    store = _store(path, url)
    pattern = src.params.get("members")
    found = _matching(store, pattern)
    for folder in sorted({store.members[k].folder for k in found}):
        _decoder(store.folders[folder], url)      # a folder this reader cannot unpack is refused here
    store.want(found)
    layouts = [store.layout(k) for k in found]      # every member's header: one pass over the folders
    forms = Counter((lay.c, lay.z, lay.dtype.name) for lay in layouts)
    if len(forms) > 1:
        example: dict[tuple[int, int, str], str] = {}
        for k, lay in zip(found, layouts):
            example.setdefault((lay.c, lay.z, lay.dtype.name), store.members[k].name)
        each = [f"{n} of {c} channels, {z} planes, {dtype} (e.g. {example[c, z, dtype]!r})"
                for (c, z, dtype), n in forms.most_common(OFFERED)]
        raise ValueError(f"{url}: the members that params.members {pattern!r} matches are not of one kind: "
                         f"{'; '.join(each)}; an array's members have one number of channels and planes and one "
                         "dtype, so narrow the glob to one kind")
    channels = src.params.get("channels")
    channels = [channels] if isinstance(channels, int) and not isinstance(channels, bool) else channels
    if (not isinstance(channels, list) or not channels or len(set(channels)) != len(channels)
            or not all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c < layouts[0].c for c in channels)):
        raise ValueError(f"params.channels must list the channels of the array, each once, from 0 to "
                         f"{layouts[0].c - 1}: several are the c axis in the order given, one alone is an array "
                         f"without c; got {src.params.get('channels')!r}. {_values(store, found[0])}")
    if canvas is None:
        if len({(lay.y, lay.x) for lay in layouts}) > 1:
            raise ValueError(f"{url}: {_sizes(layouts)}, so params.canvas [height, width] must give the size of "
                             "every plane: a member sits unchanged in the centre of its planes, params.fill (0) "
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
    return _Stack(store, [found[i] for i in kept], channels, canvas, fill)
