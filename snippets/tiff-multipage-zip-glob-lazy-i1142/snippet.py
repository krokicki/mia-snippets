"""Plain multi-page TIFF videos (single-channel, uncompressed pages that follow each other from the first strip,
as tifffile and ImageJ write them) that are members of one zip, usually deflated: the url is the zip and
`params.member` the name of one TIFF in it or an fnmatch glob over its members.

The array is `zyx`: the pages of the chosen files laid end to end, files in name order, so z is time where the
files are videos.

A deflated member has no place to start reading but its beginning, so nothing is inflated that a read does not
need. Opening reads the zip's directory and the first IFD of one file (the first block of its deflate stream):
that gives the page size, the dtype and how such a file is laid out (first strip, pages, then one IFD for each
further page). Every other file's page count is then taken from its uncompressed size in the zip directory, and
checked against the file's own first IFD when a plane of it is first read. A read inflates the member it touches
up to the rows it wants, through a seekable inflater that keeps a copy of its state every few MiB, and asks the
zip for the packed bytes it expects to need in one read, so the transport fetches them in long ranges."""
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

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-multipage-zip-glob-lazy-i1142"
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS = 256         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
OPEN = 8            # members whose stream (and kept states) stay open at once
SLACK = 1024        # bytes by which a file's size may differ from what its page count makes it (a longer header)
SHOWN = 40          # kinds of files quoted in an error that lists what a zip holds
GLOB = "*?["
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
    the zip's directory entry; a read of a file's last page goes on to that end (`finish`).

    The packed bytes are `packed` bytes of `base` from `where`. They are asked for in one read as far as the
    inflated offset a read ends at is expected to need them (`aim`, when the caller knows it will go further),
    by the member's own ratio and a little more, and where a stream is read on and on, an eighth of what is
    behind the cursor: `io` turns a long read into range requests of 8 MiB, four at a time, where reads of the
    inflater's own size would each be a request of 1 MiB."""

    def __init__(self, base: BinaryIO, where: int, packed: int, size: int, crc: int, name: str):
        self._base, self._where, self._packed, self._size, self._want, self._name = base, where, packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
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

    def _more(self, c: _Cursor, upto: int) -> bytes:
        """The next packed bytes for the cursor's inflater, which is to reach the inflated offset `upto`."""
        at, held = self._held
        if not at <= c.fed < at + len(held):
            left = self._packed - c.fed
            if left <= 0:
                raise OSError(f"zip member {self._name!r}: its deflate stream ends after {c.out} inflated bytes, "
                              f"its directory entry says {self._size}")
            want = 1                        # bytes fetched before: to the end of their block of the cache
            if c.fed >= self._far:
                need = (max(upto, self.aim, c.out) - c.out) * self._packed / max(self._size, 1)
                want = min(AHEAD, max(int(need * 17 / 16) + SPARE, min(PIECE, c.fed // 8)))
            start = self._where + c.fed
            stop = min(self._where + self._packed, -(-(start + want) // GRID) * GRID)
            self._base.seek(start)
            held = self._base.read(stop - start)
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
        while self._summed < self._size and self._pos < self._size:
            self.read(BLOCK)


class _Head:
    """What a file's first IFD says: its `page` (ny, nx), the dtype as `stored`, the offset `start` of the first
    page's pixels, the `count` of pages that follow each other from there, and `follows`, the offset of the
    second IFD (0: there is none)."""

    def __init__(self, page: tuple[int, int], stored: np.dtype, start: int, count: int, follows: int):
        self.page, self.stored, self.start, self.count, self.follows = page, stored, start, count, follows
        self.nbytes = page[0] * page[1] * stored.itemsize

    def kind(self) -> str:
        return f"{self.page[0]} x {self.page[1]} {self.stored.newbyteorder('=').name}"


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never an image, and no glob takes it."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _kinds(infos: list[zipfile.ZipInfo]) -> str:
    """Files by the pattern of their names (every run of digits as `#`): how many there are of each, their sizes
    and the first one's name. A zip of 213 sample folders is a dozen lines, and a glob is read off them."""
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


def _open_zip(url: str, io: IO) -> tuple[BinaryIO, zipfile.ZipFile]:
    """(the zip's bytes, its directory) for the zip at `url`: read by range where it can be (a plain zip url, a
    stored zip in a zip), else staged whole with `io.fetch` (a deflated zip in a zip, a server without Range)."""
    path = url.find("/", url.find("://") + 3)       # as `io` splits: "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    outer, inner = (url, "") if at < 0 else (url[:at], url[at + 2:])
    if any(ch in inner for ch in GLOB) or _is_tiff(inner):
        raise ValueError(f"the url names the zip alone and params.member the TIFFs in it: write the url as {outer} "
                         f"and set params.member to {inner!r}; got {url}")
    try:
        try:
            base = io.open(url)
            if isinstance(base, stdio.RawIOBase):   # range reads: one buffer of a block serves zipfile's small reads
                buffered = stdio.BufferedReader(base, GRID)
                z = zipfile.ZipFile(buffered)
                buffered.detach()                   # the members are read from `base` itself, in long reads
            else:
                z = zipfile.ZipFile(base)
            return base, z
        except NeedsFetch:
            base = open(io.fetch(url), "rb")
            return base, zipfile.ZipFile(base)
    except KeyError:
        if not inner:
            raise
        files = [n for n in io.list(outer) if not n.endswith("/")]
        raise ValueError(f"{outer} has no member {inner!r}; it holds: {_quote([repr(n) for n in files])}") from None
    except zipfile.BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the TIFFs, and params.member "
                         "the TIFFs in it") from None


def _select(z: zipfile.ZipFile, url: str, member: object) -> list[zipfile.ZipInfo]:
    """The members `params.member` names: the one of that name, else those its glob matches, sorted by name."""
    if isinstance(member, str) and member in z.NameToInfo and not z.NameToInfo[member].is_dir():
        found = [z.NameToInfo[member]]
    elif isinstance(member, str) and any(ch in member for ch in GLOB):
        found = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)
                        and fnmatchcase(i.filename, member)), key=lambda i: i.filename)
    else:
        found = []
    other = [i for i in found if not _is_tiff(i.filename)]
    if found and not other:
        return found
    if other:
        said = f"{member!r} matches {len(other)} file{'s' * (len(other) > 1)} not named .tif or .tiff ({_kinds(other)})"
    elif isinstance(member, str) and any(ch in member for ch in GLOB):
        said = f"{member!r} matches no file"
    else:
        said = "is not set" if member is None else f"{member!r} is not a file"
    raise ValueError(f"params.member {said} in {url}; it is the full name of one TIFF in that zip, or a glob over "
                     f"the names (fnmatch; `*` also crosses `/`), e.g. '*/*_img.tiff'; {_offers(z)}")


def _stream(base: BinaryIO, info: zipfile.ZipInfo, where: str) -> BinaryIO:
    """A member's bytes as a seekable file."""
    if info.flag_bits & 1:
        raise ValueError(f"{where} is encrypted")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        method = METHODS.get(info.compress_type, "unknown")
        raise ValueError(f"{where} is packed with zip method {info.compress_type} ({method}); this snippet reads "
                         "stored and deflated members")
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{where}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == zipfile.ZIP_STORED:
        return stdio.BufferedReader(_Part(base, data, info.compress_size), READ)
    return _Inflated(base, data, info.compress_size, info.file_size, info.CRC, where)


def _next_ifd(fh: BinaryIO, tif: tifffile.TiffFile, offset: int) -> int:
    """The offset of the IFD that follows the one at `offset` (0: none), from its own last word."""
    order = "<" if tif.byteorder == "<" else ">"
    count, entry, word = ("Q", 20, "Q") if tif.is_bigtiff else ("H", 12, "I")   # entry count, entry bytes, offset
    fh.seek(offset)
    n = struct.unpack(order + count, fh.read(struct.calcsize(count)))[0]
    fh.seek(offset + struct.calcsize(count) + entry * n)
    return struct.unpack(order + word, fh.read(struct.calcsize(word)))[0]


def _run(page: tifffile.TiffPage, nbytes: int) -> int | None:
    """Where a page's image starts when it is one run of `nbytes` bytes in the file, else None."""
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or sum(counts) != nbytes:
        return None
    if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    return int(offsets[0])


def _shape(description: str) -> list[int]:
    """The shape that tifffile wrote into a first page's description (`{"shape": [2000, 128, 128]}`), else []."""
    try:
        said = json.loads(description).get("shape") if description.startswith("{") else None
    except (ValueError, AttributeError):
        return []
    return list(said) if isinstance(said, list) and all(type(n) is int for n in said) else []


def _head(fh: BinaryIO, info: zipfile.ZipInfo, where: str) -> _Head:
    """What the first IFD of the TIFF in `fh` says, and whether it is a file this snippet reads: single-channel
    uncompressed pages that follow each other from the first strip, the other IFDs behind them. Only the head of
    the file is read."""
    fh.seek(0)                  # tifffile takes the stream's place for the start of the file
    try:
        tif = tifffile.TiffFile(fh)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{where} is not a TIFF file ({e})") from None
    try:
        first = tif.pages.first
        if first.dtype is None or len(first.shape) != 2:
            raise ValueError(f"{where}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                             f"samples a pixel, {first.bitspersample} bits); this snippet reads single-channel "
                             "(grey or palette-indexed) pages")
        stored = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        page, nbytes = (int(first.shape[0]), int(first.shape[1])), int(first.nbytes)
        start = _run(first, nbytes) if first.is_final else None
        if start is None:
            raise ValueError(f"{where}: its pages are not plain pixels in one run (TIFF compression "
                             f"{int(first.compression)}, predictor {int(first.predictor)}, "
                             f"{len(first.dataoffsets)} strips or tiles of {sum(first.databytecounts):,} B for a page "
                             f"of {nbytes:,} B); this snippet reads uncompressed pages")
        if tif.is_ome:
            raise ValueError(f"{where} is an OME-TIFF: its axes and the order of its planes are in its OME-XML, "
                             "which this snippet does not read; it reads plain multi-page TIFFs")
        channels = int((tif.imagej_metadata or {}).get("channels", 1)) if tif.is_imagej else 1
        if channels > 1:
            raise ValueError(f"{where} is an ImageJ stack of {channels} channels; this snippet reads single-channel "
                             "files, every page a frame")
        said = _shape(first.description)
        if said:
            lead = said[:-2] if tuple(said[-2:]) == page else said[:-3] if (
                tuple(said[-3:-1]) == page and said[-1] == 1) else []
            if sum(n > 1 for n in lead) > 1:
                raise ValueError(f"{where}: its description gives the shape {list(said)}, more than one axis before "
                                 "y and x; this snippet reads files that are one run of frames")
        follows = _next_ifd(fh, tif, first.offset)
    finally:
        tif.close()
    least = 36 if tif.is_bigtiff else 18        # the bytes of an IFD of one tag
    if follows == 0:
        if info.file_size - start >= 2 * nbytes:
            raise ValueError(f"{where} has one IFD for a page of {nbytes:,} B, and {info.file_size - start:,} B "
                             "from its first strip on (a stack whose planes are counted in its description alone, "
                             "as ImageJ writes one of over 4 GB); this snippet takes the pages from the IFDs")
        return _Head(page, stored, start, 1, 0)
    count, odd = divmod(follows - start, nbytes) if follows > start else (0, 0)
    if count < 2 or odd >= min(nbytes, 16) or info.file_size - follows < (count - 1) * least:
        raise ValueError(f"{where}: its first page's pixels are {nbytes:,} B from byte {start} and its second IFD is "
                         f"at byte {follows} of {info.file_size:,}: the pages do not follow each other from the "
                         "first strip with the other IFDs behind them (an IFD before each page, or pages apart); "
                         "this snippet reads files whose pixels are one run")
    return _Head(page, stored, start, count, follows)


class _Run:
    """The pages of the files, end to end, as zyx."""

    axes = "zyx"
    access = "plane"        # what a read costs is the way to its plane; the rows of a plane cost nothing more
    voxel_size_nm = None    # a plain TIFF states none: its resolution tags are a print size

    def __init__(self, base: BinaryIO, infos: list[zipfile.ZipInfo], url: str, member: object):
        self._base, self._infos, self._url, self._member = base, infos, url, member
        self._lock = threading.Lock()
        self._open: OrderedDict[int, BinaryIO] = OrderedDict()
        self._heads: dict[int, _Head] = {}
        counts = self._count()
        self._starts = [0]                  # file k holds the planes [starts[k], starts[k + 1])
        for n in counts:
            self._starts.append(self._starts[-1] + n)
        self.shape = (self._starts[-1], *self._model.page)
        self.dtype = self._model.stored.newbyteorder("=")

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def _where(self, k: int) -> str:
        return f"{self._url}::{self._infos[k].filename}"

    def _handle(self, k: int) -> BinaryIO:
        """File k's stream; the OPEN files read last stay open, with the inflater states kept for them."""
        fh = self._open.pop(k, None)
        if fh is None:
            fh = _stream(self._base, self._infos[k], self._where(k))
        self._open[k] = fh
        while len(self._open) > OPEN:
            self._open.popitem(last=False)
        return fh

    def _read_head(self, k: int) -> _Head:
        hint = "; params.member chooses the TIFFs: narrow its glob" if len(self._infos) > 1 else ""
        try:
            return _head(self._handle(k), self._infos[k], self._where(k))
        except ValueError as e:
            raise ValueError(f"{e}{hint}") from None

    def _fit(self, size: int) -> tuple[int, float]:
        """(pages, bytes over) of a file of `size` bytes laid out as the model file is: `fixed` bytes that every
        file has, and for each page its pixels and, but for the first, `tail` bytes behind them."""
        per = self._model.nbytes + self._tail
        n = max(1, round((size - self._fixed + self._tail) / per))
        return n, size - self._fixed - n * per + self._tail

    def _count(self) -> list[int]:
        """The pages of each file. One file's first IFD is read: its pages are counted to its second IFD, and what
        lies behind them is the IFDs of its further pages. Every other file's count is what its size in the zip
        directory makes it, laid out alike."""
        infos = self._infos
        first = model = self._heads[0] = self._read_head(0)
        k = 0
        if first.count == 1:    # one page says nothing of what a further page takes: ask a file of another size
            k = next((j for j, i in enumerate(infos) if abs(i.file_size - infos[0].file_size) > SLACK), 0)
            if k:
                model = self._heads[k] = self._read_head(k)
        if (model.page, model.stored) != (first.page, first.stored) or (k and model.count == 1):
            raise ValueError(f"params.member {self._member!r} matches files of several kinds in {self._url}: "
                             f"{infos[0].filename!r} ({infos[0].file_size:,} B) is {first.count} page of "
                             f"{first.kind()}, {infos[k].filename!r} ({infos[k].file_size:,} B) {model.count} "
                             f"page{'s' * (model.count > 1)} of {model.kind()}. Files of one array share a page "
                             f"size, a dtype and a layout{self._narrow()}")
        self._model = model
        self._tail = (infos[k].file_size - model.follows) / (model.count - 1) if model.count > 1 else 0.0
        self._fixed = infos[k].file_size - model.count * model.nbytes - (model.count - 1) * self._tail
        slack = min(SLACK, (model.nbytes + self._tail) / 4)
        fits = [self._fit(i.file_size) for i in infos]
        for j, h in self._heads.items():
            fits[j] = (h.count, 0.0)        # counted from its own IFD
        odd = [i for i, (_, over) in zip(infos, fits) if abs(over) > slack]
        if odd:
            raise ValueError(f"params.member {self._member!r} matches {len(odd)} file{'s' * (len(odd) > 1)} in "
                             f"{self._url} whose size is not a whole number of pages of {model.kind()} laid out as "
                             f"in {infos[k].filename!r} ({model.count} pages from byte {model.start}, "
                             f"{infos[k].file_size:,} B): {_kinds(odd)}. Files of another page size or dtype make "
                             f"another array{self._narrow()}")
        return [n for n, _ in fits]

    def _narrow(self) -> str:
        return f"; narrow the glob to files of one kind. It matches: {_kinds(self._infos)}"

    def _same(self, k: int, want: _Head, got: _Head, count: int) -> None:
        """Refuse file k where its own first IFD is not what the array took it for."""
        if (got.page, got.stored, got.count) != (want.page, want.stored, count):
            raise ValueError(f"{self._where(k)} ({self._infos[k].file_size:,} B) is {got.count} "
                             f"page{'s' * (got.count > 1)} of {got.kind()} by its first IFD, and was taken for "
                             f"{count} of {want.kind()} from its size in the zip directory; the planes of this "
                             f"array would not be where it says{self._narrow()}")

    def _first(self, k: int) -> int:
        """Where file k's first page starts, from its own first IFD, which is checked the first time."""
        head = self._heads.get(k)
        if head is None:
            head = self._read_head(k)
            self._same(k, self._model, head, self._starts[k + 1] - self._starts[k])
            self._heads[k] = head
        return head.start

    def _rows(self, k: int, plane: int, lo: int, hi: int, last: int) -> np.ndarray:
        """Rows [lo, hi) of page `plane` of file k; this read goes as far as the page `last` of it."""
        start, m = self._first(k), self._model
        row = m.page[1] * m.stored.itemsize
        fh = self._handle(k)
        if isinstance(fh, _Inflated):
            fh.aim = start + last * m.nbytes + hi * row
        fh.seek(start + plane * m.nbytes + lo * row)
        data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._where(k)}: page {plane} ends after {len(data)} of {(hi - lo) * row} bytes")
        if isinstance(fh, _Inflated) and plane == self._starts[k + 1] - self._starts[k] - 1 and hi == m.page[0]:
            fh.finish()         # the end of the last page: the IFDs behind it are little, and the CRC is at their end
        return np.frombuffer(data, m.stored).reshape(hi - lo, m.page[1])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        zs = range(nz)[region.get("z", slice(None))]
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        one = not isinstance(zs, range)
        wanted = [int(zs)] if one else list(zs)
        shape = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        if not wanted or np.size(ys) == 0:
            return np.empty((() if one else (len(wanted),)) + shape, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        places = [(k, g - self._starts[k]) for g in wanted for k in [bisect_right(self._starts, g) - 1]]
        last: dict[int, int] = {}
        for k, p in places:
            last[k] = max(p, last.get(k, 0))
        planes = []
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for k, p in places:
                rows = self._rows(k, p, lo, hi, last[k])
                planes.append(rows[ys - lo][..., xs].astype(self.dtype, copy=False))
        return np.array(planes[0]) if one else np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} takes one url, the zip that holds the TIFFs, and params.member for the TIFFs in "
                         f"it; got {len(src.urls)} urls")
    url = src.urls[0]
    base, z = _open_zip(url, io)
    try:
        return _Run(base, _select(z, url, src.params.get("member")), url, src.params.get("member"))
    except BaseException:
        base.close()
        raise
