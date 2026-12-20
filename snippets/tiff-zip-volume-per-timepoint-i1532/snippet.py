"""A time series kept as one multi-page TIFF per time point, the files members of one zip (deflated or stored),
as ONE array with a `t` axis: `tzyx` where the pages of a file are its planes, `tcyx` where they are channels
(views). The urls are `<zip url>::<glob>` (or members by name), and `params.axes` names the page axis.

- Frame i is the file with the i-th smallest number in its name, the number read as a number (`vol_2` before
  `vol_10`; `vol_31` .. `vol_40` are frames 0 .. 9).
- The pages are found through each file's IFD chain, so any page layout is read: libtiff's (the strips of a
  page, then its IFD, page after page), tifffile's, ImageJ's. Pages may be compressed (Deflate, PackBits, LZW,
  ...): only the strips under a read are decoded.
- A deflated member has no place to start reading but its beginning. It is inflated in place through a seekable
  inflater that keeps a copy of its state every few MiB; neither the packed nor the inflated member is held
  whole, in memory or on disk. The packed bytes a read needs are asked for in one long read, the member's local
  header with them, because a host that limits requests counts each one.

Opening reads the zip's directory and walks the IFD chain of the FIRST file (that member, whole). Every other
file is taken to be laid out like it and is checked against it when a frame of it is read. See README.md."""
import io as stdio
import json
import re
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from collections import OrderedDict
from fnmatch import fnmatchcase
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-zip-volume-per-timepoint-i1532"
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS = 256         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
SLACK = 1 << 10     # bytes allowed for a local header's extra field, which the zip's directory does not give
OPEN = 4            # files whose stream (with its kept states) and IFDs stay open at once
TAIL = 1 << 26      # the most bytes behind a file's last page that are inflated to check the member's CRC
SHOWN = 40          # names or kinds quoted in an error
GLOB = "*?["
JPEG = (6, 7, 33007, 34892)     # compressions whose strips are not decoded from their own bytes alone
AXES = {"zyx": "the pages of a file are the planes of one volume: the array is tzyx, a file per time point",
        "cyx": "the pages of a file are channels (views, angles) of one time point, not depths: the array is tcyx, "
               "a file per time point"}
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own (a stored member). The place in the
    base file is set before every read, so several parts share one base."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        self._base, self._offset, self._length, self._pos = base, offset, length, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._length)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._length if n is None or n < 0 else min(self._length, self._pos + n)
        if end <= self._pos:
            return b""
        self._base.seek(self._offset + self._pos)
        parts, left = [], end - self._pos
        while left:                         # a raw base may return fewer bytes than asked for
            piece = self._base.read(left)
            if not piece:
                break
            parts.append(piece)
            left -= len(piece)
        data = b"".join(parts)
        self._pos += len(data)
        return data

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


class _Cursor:
    """An inflater somewhere in the stream: `out` inflated bytes are behind it, the last of them in `block`, and
    `fed` packed bytes have been handed to it (those it has not used yet are its `unconsumed_tail`)."""

    def __init__(self, inflater, out: int, fed: int):
        self.inflater, self.out, self.fed, self.block = inflater, out, fed, b""


class _Inflated(stdio.RawIOBase):
    """A deflated zip member as a seekable file that holds neither its packed nor its inflated bytes.

    The stream is inflated forwards in blocks of at most BLOCK bytes. Whenever a pass comes `step` inflated bytes
    past the last kept state, a copy of the inflater (zlib's `copy`: its 32 KiB window and its place in the
    stream) is kept with the offsets it stands at. A read behind the cursor, or far ahead of it, starts from a
    copy of the kept state before it. The first pass to reach the member's end checks its length and CRC against
    the zip's directory entry (`finish` goes on to that end).

    The packed bytes are asked of `base` in one read as far as the inflated offset the caller will read up to
    (`aim`) is expected to need them, by the member's own ratio and a little more; where a stream is read on
    past that, an eighth of what is behind the cursor. `io` turns a long read into range requests of 8 MiB, four
    at a time, where reads of the inflater's own size would each be a request. The first of these reads starts
    at the member's local header, which says where its data begins, so a member costs no request of its own for
    the header."""

    def __init__(self, base: BinaryIO, info: zipfile.ZipInfo, name: str):
        self._base, self._info, self._name = base, info, name
        self._packed, self._size, self._want = info.compress_size, info.file_size, info.CRC
        self._data: int | None = None       # where the member's data begins in the zip: its local header says
        self._step = max(STEP, -(-self._size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed, self._pos = 0, 0, 0     # the CRC of the first `_summed` inflated bytes
        self._held: tuple[int, bytes] = (0, b"")         # packed bytes in memory: (their offset, the bytes)
        self._far = 0                       # packed bytes asked of the base so far: those are in `io`'s block cache
        self.aim = 0                        # the inflated offset the caller will read up to

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = 0) -> int:
        pos += (0, self._pos, self._size)[whence]
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def _packed_bytes(self, fed: int, want: int) -> bytes:
        """Packed bytes of the member from its byte `fed` on, `want` or more: up to the end of a block of `io`'s
        cache, never past the member."""
        if self._data is None:
            at = self._info.header_offset
            lead = 30 + len(self._info.filename.encode()) + SLACK
            self._base.seek(at)
            head = self._base.read(-(-(at + lead + min(want, self._packed)) // GRID) * GRID - at)
            if len(head) < 30 or head[:4] != b"PK\x03\x04":
                raise ValueError(f"{self._name}: no local file header at byte {at} of the zip")
            self._data = at + 30 + sum(struct.unpack("<2H", head[26:30]))
            if fed == 0 and self._data - at < len(head):
                return head[self._data - at:self._data - at + self._packed]
        start = self._data + fed
        stop = min(self._data + self._packed, -(-(start + want) // GRID) * GRID)
        self._base.seek(start)
        return self._base.read(stop - start)

    def _more(self, c: _Cursor, upto: int) -> bytes:
        """The next packed bytes for the cursor's inflater, which is to reach the inflated offset `upto`."""
        at, held = self._held
        if not at <= c.fed < at + len(held):
            if self._packed - c.fed <= 0:
                raise OSError(f"zip member {self._name!r}: its deflate stream ends after {c.out} inflated bytes, "
                              f"its directory entry says {self._size}")
            want = 1                        # bytes fetched before: to the end of their block of the cache
            if c.fed >= self._far:
                need = (max(upto, self.aim, c.out) - c.out) * self._packed / max(self._size, 1)
                want = min(AHEAD, max(int(need * 17 / 16) + SPARE, min(PIECE, c.fed // 8)))
            held = self._packed_bytes(c.fed, want)
            if not held:
                raise OSError(f"zip member {self._name!r}: the zip ends inside its deflate stream")
            at, self._held, self._far = c.fed, (c.fed, held), max(self._far, c.fed + len(held))
        data = held[c.fed - at:c.fed - at + READ]
        c.fed += len(data)
        return data

    def _advance(self, c: _Cursor, upto: int) -> None:
        """One more block from the cursor's inflater."""
        d = c.inflater
        if d.eof:
            raise OSError(f"zip member {self._name!r} inflates to {c.out} bytes, its directory entry says {self._size}")
        data = d.unconsumed_tail or self._more(c, upto)
        try:
            c.block = d.decompress(data, BLOCK)
        except zlib.error as e:
            raise OSError(f"zip member {self._name!r}: not a deflate stream at inflated byte {c.out} ({e})") from None
        start, c.out = c.out, c.out + len(c.block)
        if c.out > self._size:
            raise OSError(f"zip member {self._name!r} inflates to more than the {self._size} bytes its directory "
                          "entry says")
        if start <= self._summed < c.out:           # the first pass over these bytes
            self._crc = zlib.crc32(c.block[self._summed - start:], self._crc)
            self._summed = c.out
            if self._summed == self._size and self._crc != self._want:
                raise OSError(f"zip member {self._name!r} inflates to CRC {self._crc:08x}, its directory entry "
                              f"says {self._want:08x}")
        if c.out >= self._at[-1] + self._step and c.out < self._size:
            self._marks.append((c.out, c.fed, d.copy()))     # the copy keeps its unconsumed tail
            self._at.append(c.out)

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        parts = []
        while self._pos < end:
            c = self._cursor
            out, fed, kept = self._marks[bisect_right(self._at, self._pos) - 1]
            if self._pos < c.out - len(c.block) or out > c.out:     # behind the cursor, or a kept state is nearer
                c = self._cursor = _Cursor(kept.copy(), out, fed)
            if self._pos >= c.out:
                self._advance(c, end)
                continue
            first = self._pos - (c.out - len(c.block))
            piece = c.block[first:first + end - self._pos]
            parts.append(piece)
            self._pos += len(piece)
        at, held = self._held
        if len(held) > GRID:                # a long read is not kept: what the cursor has not had of it, if little
            rest = held[max(0, self._cursor.fed - at):]
            self._held = (max(at, self._cursor.fed), rest) if len(rest) <= GRID else (0, b"")
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)

    def finish(self) -> None:
        """Inflate what is left behind the place of the last read, when no pass has been there: the member's
        length and CRC are checked at its end."""
        self.aim = self._size
        while self._summed < self._size and self._pos < self._size:
            self.read(BLOCK)


class _Layout:
    """What the first file says: its `page` (ny, nx), the dtype as `stored`, the `count` of its pages, `says`
    what the header calls them ('z', 'c', 't' or None) and `said`, the header's words for an error."""

    def __init__(self, page: tuple[int, int], stored: np.dtype, count: int, says: str | None, said: str):
        self.page, self.stored, self.count, self.says, self.said = page, stored, count, says, said

    def kind(self) -> str:
        return f"{self.count} page{'s' * (self.count != 1)} of {self.page[0]} x {self.page[1]} " \
               f"{self.stored.newbyteorder('=').name}"


class _File:
    """One open member: its stream and tifffile's view of it, whose pages are read from the IFD chain as far as
    they are asked for."""

    def __init__(self, fh: BinaryIO, tif: tifffile.TiffFile, size: int):
        self.fh, self.tif, self.size = fh, tif, size

    def aim(self, offset: int) -> None:
        if isinstance(self.fh, _Inflated):
            self.fh.aim = min(self.size, offset)


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never an image, and no glob takes it."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _kinds(infos: list[zipfile.ZipInfo]) -> str:
    """Files by the pattern of their names (every run of digits as `#`): how many there are of each, their sizes
    and the first one's name. A zip of many numbered files is a few lines, and a glob is read off them."""
    kinds: dict[str, list[zipfile.ZipInfo]] = {}
    for i in infos:
        kinds.setdefault(re.sub(r"\d+", "#", i.filename), []).append(i)
    out = []
    for pattern, members in kinds.items():
        sizes = sorted({i.file_size for i in members})
        size = f"{sizes[0]:,} B" if len(sizes) == 1 else f"{sizes[0]:,} to {sizes[-1]:,} B"
        out.append(f"{pattern!r}: {len(members)} file{'s' * (len(members) > 1)} of {size}, e.g. "
                   f"{members[0].filename!r}")
    return _quote(out)


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFF files by name pattern, with their uncompressed sizes."""
    files = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)), key=lambda i: i.filename)
    tiffs = [i for i in files if _is_tiff(i.filename)]
    others = [i for i in files if not _is_tiff(i.filename)]
    out = f"its {len(tiffs)} TIFF files are, with # for a number: {_kinds(tiffs)}" if tiffs else (
        "it holds no .tif or .tiff file")
    if others:
        out += f"; other members: {_kinds(others)}"
    return out


def _split(url: str) -> tuple[str, str]:
    """(zip url, member name or glob) of `<zip url>::<member>`, split as `io` splits it; no member: ''."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    return (url, "") if at < 0 else (url[:at], url[at + 2:])


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, zipfile.ZipFile]:
    """(the zip's bytes, its directory) for the zip at `url`, read by range."""
    base = io.open(url)
    try:
        if isinstance(base, stdio.RawIOBase):   # range reads: one buffer of a block serves zipfile's small reads
            buffered = stdio.BufferedReader(base, GRID)
            z = zipfile.ZipFile(buffered)
            buffered.detach()                   # the members are read from `base` itself, in long reads
        else:
            z = zipfile.ZipFile(base)
    except zipfile.BadZipFile as e:
        base.close()
        raise ValueError(f"{url} is not a zip ({e}); a url is `<zip url>::<member or glob>`") from None
    except BaseException:
        base.close()
        raise
    return base, z


def _select(z: zipfile.ZipFile, url: str, members: list[str]) -> list[zipfile.ZipInfo]:
    """The files the urls name: for each, the member of that name, else those its glob matches."""
    found: dict[str, zipfile.ZipInfo] = {}
    for member in members:
        if member in z.NameToInfo and not z.NameToInfo[member].is_dir():
            hits = [z.NameToInfo[member]]
        elif any(ch in member for ch in GLOB):
            hits = [i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)
                    and fnmatchcase(i.filename, member)]
        else:
            hits = []
        other = [i for i in hits if not _is_tiff(i.filename)]
        if not hits or other:
            said = f"{member!r} matches {len(other)} file{'s' * (len(other) > 1)} not named .tif or .tiff " \
                   f"({_kinds(other)})" if other else "the url names no member" if not member else (
                       f"{member!r} matches no file" if any(ch in member for ch in GLOB) else f"{member!r} is not a file")
            raise ValueError(f"{said} in {url}. {NAME} reads the TIFFs of one time series, a file per time point: a "
                             f"url is a glob over the zip's member names (fnmatch; `*` also crosses `/`), "
                             f"'{url}::gt/vol_*.tif', or one member in full; {_offers(z)}")
        for i in hits:
            found[i.filename] = i
    return sorted(found.values(), key=lambda i: i.filename)


def _order(infos: list[zipfile.ZipInfo], url: str) -> tuple[list[zipfile.ZipInfo], list[int]]:
    """The files in the order they were taken, and the number of each: the one number in their names that differs
    from file to file, read as a number (`vol_2` before `vol_10`). Names that differ in anything else, or in
    two numbers, do not say their order and are refused."""
    parts = [re.split(r"(\d+)", i.filename) for i in infos]     # text, digits, text, ..., text
    if len(infos) == 1:                                         # one frame: its number is the last in its name
        return infos, [int(parts[0][-2]) if len(parts[0]) > 1 else 0]
    hint = (f"; the files of one series are named alike but for one number, which orders them. The urls match in "
            f"{url}, with # for a number: {_kinds(infos)}")
    if len({tuple(p[0::2]) for p in parts}) > 1:
        raise ValueError(f"the {len(infos)} files differ in more than a number in their names, which says nothing "
                         f"of their order{hint}")
    varying = [j for j in range(1, len(parts[0]), 2) if len({p[j] for p in parts}) > 1]
    if len(varying) != 1:
        raise ValueError(f"the {len(infos)} files differ in {len(varying)} numbers of their names "
                         f"({infos[0].filename!r}, {infos[-1].filename!r}): which of them is time is not "
                         f"said{hint}")
    numbers = [int(p[varying[0]]) for p in parts]
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"two of the {len(infos)} files have the same number in their names{hint}")
    order = sorted(range(len(infos)), key=numbers.__getitem__)
    return [infos[j] for j in order], [numbers[j] for j in order]


def _stream(base: BinaryIO, info: zipfile.ZipInfo, where: str) -> BinaryIO:
    """A member's bytes as a seekable file."""
    if info.flag_bits & 1:
        raise ValueError(f"{where} is encrypted")
    if info.compress_type == zipfile.ZIP_DEFLATED:
        return _Inflated(base, info, where)
    if info.compress_type != zipfile.ZIP_STORED:
        method = METHODS.get(info.compress_type, "unknown")
        raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); {NAME} reads "
                         "stored and deflated members")
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
    data = info.header_offset + 30 + sum(struct.unpack("<2H", head[26:30]))
    return stdio.BufferedReader(_Part(base, data, info.compress_size), GRID)


def _stated(tif: tifffile.TiffFile, page: tuple[int, int]) -> tuple[int | None, str | None, str]:
    """(the pages the header counts or None, what it calls them: 'z', 'c', 't' or None, its words) for the open
    file, from the first page's description alone: ImageJ's, or the shape tifffile wrote."""
    if tif.is_imagej:
        meta = tif.imagej_metadata or {}
        said = "ImageJ " + " ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in meta)
        sizes = {a: int(meta.get(k, 1)) for a, k in (("c", "channels"), ("z", "slices"), ("t", "frames"))}
        long = [a for a, n in sizes.items() if n > 1]
        if len(long) > 1:
            raise ValueError(f"is a hyperstack ({said}): its pages run along several axes, and {NAME} reads files "
                             "whose pages are one axis, the planes or the channels of one time point")
        count = int(meta.get("images", 1))
        return count, long[0] if long else "z" if count > 1 else None, said
    try:
        shaped = json.loads(tif.pages.first.description) if tif.pages.first.description.startswith("{") else {}
    except (ValueError, AttributeError):
        shaped = {}
    shape = shaped.get("shape") if isinstance(shaped, dict) else None
    if not isinstance(shape, list) or not all(type(n) is int and n > 0 for n in shape) or len(shape) < 2:
        return None, None, "a plain multi-page TIFF: no ImageJ, OME or tifffile description"
    said = f"tifffile description shape {shape}" + (f" axes {shaped['axes']!r}" if "axes" in shaped else "")
    lead = shape[:-2] if tuple(shape[-2:]) == page else shape[:-3] if (
        tuple(shape[-3:-1]) == page and shape[-1] == 1) else None
    if lead is None:
        return None, None, said
    if sum(n > 1 for n in lead) > 1:
        raise ValueError(f"has several axes before y and x ({said}), and {NAME} reads files whose pages are one "
                         "axis, the planes or the channels of one time point")
    axes = shaped.get("axes")
    named = [a.lower() for a, n in zip(axes, lead) if n > 1] if isinstance(axes, str) and len(axes) == len(shape) else []
    return int(np.prod(lead, dtype=np.int64)), named[0] if named and named[0] in "zct" else None, said


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a page whose strips can be decoded one by one, each a run of whole rows: not tiled,
    every strip present, no JPEG (its strips need the page's tables). None for any other page, which is decoded
    whole."""
    if page.is_tiled or page.imagedepth != 1 or int(page.compression) in JPEG:
        return None
    rps = min(int(page.rowsperstrip), int(page.imagelength))
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-int(page.imagelength) // rps):
        return None
    return rps if all(offsets) and all(counts) else None


class _Series:
    """The files as one array with a time axis, a file per time point: `tzyx` or `tcyx`."""

    voxel_size_nm = None    # none is reported: see the README
    access = "frame"        # a read costs its time point's file, up to the last page it wants

    def __init__(self, base: BinaryIO, infos: list[zipfile.ZipInfo], numbers: list[int], url: str, axes: object):
        self._base, self._infos, self._url = base, infos, url
        self.numbers = numbers              # the number in each file's name, in the order of the array
        self._lock = threading.Lock()
        self._open: OrderedDict[int, _File] = OrderedDict()
        self._layout = m = self._first()
        said = f"{len(infos)} file{'s' * (len(infos) > 1)} in {url}, the first ({infos[0].filename!r}) {m.kind()}, " \
               f"{m.said}"
        choices = "; ".join(f"{k!r}: {v}" for k, v in AXES.items())
        if axes is None:
            if m.says == "t":
                raise ValueError(f"the header calls the pages of a file frames: {said}. {NAME} reads a file per "
                                 "time point; a file that holds the time points itself is another reader's. If "
                                 f"the header is wrong, params.axes says what the pages are: {choices}")
            if m.says is None:
                raise ValueError(f"params.axes is not set, and the files do not say what their pages are: {said}. "
                                 f"It can be {choices}. Take it from the record's documents")
            axes = m.says + "yx"
        if axes not in AXES:
            raise ValueError(f"params.axes is {axes!r}; it names the axes of one file, pages first, and can be "
                             f"{choices}. Here: {said}")
        self.axes = "t" + axes
        self.shape = (len(infos), m.count, *m.page)
        self.dtype = m.stored.newbyteorder("=")

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._infos[k].filename}"

    def _file(self, k: int, upto: int) -> _File:
        """File k, open; the OPEN files read last stay open, with the inflater states kept for them. A file that
        is opened here will be read up to its byte `upto`."""
        f = self._open.pop(k, None)
        if f is None:
            info, where = self._infos[k], self._where(k)
            fh = _stream(self._base, info, where)
            if isinstance(fh, _Inflated):
                fh.aim = min(info.file_size, upto)
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{where} is not a TIFF file ({e})") from None
            tif.pages.useframes = False     # every page from its own IFD: each is checked against the first
            tif.pages.cache = True          # and read once: an IFD read again is a seek back in the stream
            f = _File(fh, tif, info.file_size)
        self._open[k] = f
        while len(self._open) > OPEN:
            self._open.popitem(last=False)[1].tif.close()
        return f

    def _first(self) -> _Layout:
        """What the first file is, from its IFD chain, which is walked to its end: the member is read whole."""
        info, where = self._infos[0], self._where(0)
        f = self._file(0, info.file_size)
        first = f.tif.pages.first
        if first.dtype is None or len(first.shape) != 2:
            raise ValueError(f"{where}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                             f"samples a pixel, {first.bitspersample} bits); {NAME} reads single-channel (grey or "
                             "palette-indexed) pages")
        if f.tif.is_ome:
            raise ValueError(f"{where} is an OME-TIFF: its axes and the order of its planes are in its OME-XML, "
                             f"which {NAME} does not read")
        page = (int(first.shape[0]), int(first.shape[1]))
        try:
            stated, says, said = _stated(f.tif, page)
        except ValueError as e:
            raise ValueError(f"{where} {e}") from None
        count = len(f.tif.pages)
        if isinstance(f.fh, _Inflated) and info.file_size - f.fh.tell() <= TAIL:
            f.fh.finish()       # what is behind the last IFD is little, and the member's CRC is at its end
        if stated is not None and stated != count:
            raise ValueError(f"{where}: its header counts {stated} pages ({said}) and its IFD chain holds {count}; "
                             f"{NAME} finds every page by its own IFD (a stack that ImageJ or tifffile wrote "
                             "behind one IFD is another reader's)")
        return _Layout(page, np.dtype(first.dtype).newbyteorder("<" if f.tif.byteorder == "<" else ">"), count,
                       says, said)

    def _page(self, f: _File, k: int, p: int) -> tifffile.TiffPage:
        """Page p of file k, checked against the first file: the files of a series are laid out alike."""
        m = self._layout
        differs = f"{NAME} takes every file of a series to be {m.kind()}, as the first is " \
                  f"({self._infos[0].filename!r}); narrow the glob to the files of one kind. It matches: " \
                  f"{_kinds(self._infos)}"
        try:
            page = f.tif.pages[p]
            if p == m.count - 1 and len(f.tif.pages) != m.count:
                raise IndexError
        except IndexError:
            raise ValueError(f"{self._where(k)} holds {len(f.tif.pages)} pages. {differs}") from None
        if not isinstance(page, tifffile.TiffPage) or tuple(page.shape) != m.page or page.dtype is None or (
                np.dtype(page.dtype).newbyteorder("=") != m.stored.newbyteorder("=")):
            raise ValueError(f"{self._where(k)}: its page {p} is {getattr(page, 'dtype', None)} "
                             f"{tuple(getattr(page, 'shape', ()))}. {differs}")
        return page

    def _rows(self, k: int, p: int, lo: int, hi: int, last: int) -> np.ndarray:
        """Rows [lo, hi) of page p of file k, in the native byte order; this read goes as far as the page `last`
        of that file. Of an uncompressed page the rows are read; of a page in strips, the strips that hold them
        are decoded; any other page (tiles, JPEG) is decoded whole."""
        m, info = self._layout, self._infos[k]
        ny, nx = m.page
        expected = info.file_size * (last + 1) // m.count + SPARE     # pages are about as long as each other
        f = self._file(k, expected)
        f.aim(expected)
        page = self._page(f, k, p)
        where = f"{self._where(k)}, page {p}"
        rps = _strips(page)
        if rps is None:
            f.aim(info.file_size)
            whole = np.asarray(page.asarray())
            if whole.shape != (ny, nx):
                raise ValueError(f"{where} decodes to {whole.shape}, not ({ny}, {nx})")
            out = whole[lo:hi].astype(self.dtype, copy=False)
        else:
            offsets, counts = page.dataoffsets, page.databytecounts
            row = nx * m.stored.itemsize
            plain = int(page.compression) == 1 and page.predictor == 1 and page.fillorder == 1 and all(
                counts[s] == min(rps, ny - s * rps) * row for s in range(len(counts)))
            parts = []
            for s in range(lo // rps, (hi - 1) // rps + 1):
                rows = min(rps, ny - s * rps)
                a, b = (max(lo, s * rps) - s * rps, min(hi, s * rps + rows) - s * rps) if plain else (0, rows)
                f.fh.seek(int(offsets[s]) + (a * row if plain else 0))
                want = (b - a) * row if plain else int(counts[s])
                data = f.fh.read(want)
                if len(data) != want:
                    raise OSError(f"{where}: strip {s} ends after {len(data)} of {want} bytes")
                if plain:
                    parts.append(np.frombuffer(data, m.stored).reshape(b - a, nx).astype(self.dtype, copy=False))
                    continue
                segment = page.decode(data, s)[0]
                if segment is None or segment.size < rows * nx or segment.size % nx:
                    raise ValueError(f"{where}: strip {s} decodes to "
                                     f"{'nothing' if segment is None else f'{segment.size} samples'}, not its "
                                     f"{rows} rows of {nx} pixels")
                top = max(lo, s * rps) - s * rps
                parts.append(np.asarray(segment).reshape(-1, nx)[top:min(hi, s * rps + rows) - s * rps]
                             .astype(self.dtype, copy=False))
            out = np.concatenate(parts)
        if isinstance(f.fh, _Inflated) and p == m.count - 1 and hi == ny and info.file_size - f.fh.tell() <= TAIL:
            f.fh.finish()       # the end of the last page: what is behind it is little, and the CRC is at its end
        return out

    def _pick(self, axis: str, n: int, index: object) -> tuple[list[int], bool]:
        """(the indices along an axis, whether the axis stays in the result)."""
        if isinstance(index, slice):
            return list(range(n)[index]), True
        try:
            return [range(n)[int(index)]], False
        except (IndexError, TypeError, ValueError):
            files = f" (the files numbered {_quote([str(v) for v in self.numbers])})" if axis == "t" else ""
            raise IndexError(f"{axis} {index!r} is outside this array: {axis} can be 0 to {n - 1}{files}; axes "
                             f"{self.axes}, shape {list(self.shape)}") from None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        extra = sorted(set(region) - set(self.axes))
        if extra:
            raise ValueError(f"a region of this array names {', '.join(self.axes)}; got {extra}")
        ny, nx = self.shape[-2:]
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        patch = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        ts, keep_t = self._pick("t", self.shape[0], region.get("t", slice(None)))
        ps, keep_p = self._pick(self.axes[1], self.shape[1], region.get(self.axes[1], slice(None)))
        outer = ((len(ts),) if keep_t else ()) + ((len(ps),) if keep_p else ())
        if not ts or not ps or np.size(ys) == 0:
            return np.empty(outer + patch, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        out = np.empty((len(ts) * len(ps),) + patch, self.dtype)
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for j, (k, p) in enumerate((k, p) for k in ts for p in ps):
                out[j] = self._rows(k, p, lo, hi, max(ps))[ys - lo][..., xs]
        return out.reshape(outer + patch)


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError(f"{NAME} needs a url, `<zip url>::<glob over its members>`")
    split = [_split(u) for u in src.urls]
    url = split[0][0]
    if any(z != url for z, _ in split):
        raise ValueError(f"{NAME} reads the files of one zip, one series an array; the urls name several: "
                         f"{_quote(sorted({z for z, _ in split}))}")
    base, z = _open_zip(url, io)
    try:
        infos, numbers = _order(_select(z, url, [m for _, m in split]), url)
        return _Series(base, infos, numbers, url, src.params.get("axes"))
    except BaseException:
        base.close()
        raise
