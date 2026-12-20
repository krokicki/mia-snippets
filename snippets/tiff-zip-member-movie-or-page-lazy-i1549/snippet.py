"""One single-channel TIFF that is a member of a zip, usually deflated, presented as the binding says what its
pages are, never by the header alone:

- `pages: t`: every page is a frame of one time-lapse, in page order: ONE array with a `t` axis (tyx);
- `page: k`: page k (0-based) of a stack whose pages are not time (repeated acquisitions of one fixed field of
  view), as a yx plane;
- neither: a file of one page is a yx plane; a file of several raises with what its header says and both choices.

The url is `<zip url>::<member>`. The TIFF's pages are uncompressed and follow each other from the first strip
(as tifffile and ImageJ write a stack), which is checked from its first IFD and its size in the zip's directory,
never assumed. A deflated member has no place to start reading but its beginning, so nothing is staged and
nothing is inflated that a read does not need: opening reads the zip's directory and the first block of the
member's deflate stream, and a read inflates the member up to the rows it wants, through a seekable inflater
that keeps a copy of its state every few MiB, so a later read starts from the state before it. See README.md."""
import io as stdio
import json
import re
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "tiff-zip-member-movie-or-page-lazy-i1549"
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS = 256         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
NEAR = 1 << 20      # a first IFD further into its file than this is behind the pixels
TAIL = 1 << 26      # the most bytes behind the last page that are inflated to check the member's CRC
SHOWN = 40          # name patterns quoted in an error that lists what a zip holds
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}
USAGE = "an array is one url, `<zip url>::<member>.tif`, the member named in full (no glob)"


class _Part(stdio.RawIOBase):
    """Bytes [offset, offset + length) of a seekable file as a file of its own (a stored member)."""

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
    the zip's directory entry; a read of the file's last page goes on to that end (`finish`).

    The packed bytes are `packed` bytes of `base` from `where`. They are asked for in one read as far as the
    inflated offset a read ends at is expected to need them, by the member's own ratio and a little more, and
    where a stream is read on and on, an eighth of what is behind the cursor: `io` turns a long read into range
    requests of 8 MiB, four at a time, where reads of the inflater's own size would each be a request of 1 MiB."""

    def __init__(self, base: BinaryIO, where: int, packed: int, size: int, crc: int, name: str):
        self._base, self._where, self._packed, self._size, self._want, self._name = base, where, packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed, self._pos = 0, 0, 0     # the CRC of the first `_summed` inflated bytes
        self._held: tuple[int, bytes] = (0, b"")         # packed bytes in memory: (their offset, the bytes)
        self._far = 0                       # packed bytes asked of the base so far: those are in `io`'s block cache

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
                need = (max(upto, c.out) - c.out) * self._packed / max(self._size, 1)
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
    page's pixels, the `count` of pages that follow each other from there, `says` what the header calls the
    pages ('t', 'z' or None), and `said`, the header's words for an error."""

    def __init__(self, page: tuple[int, int], stored: np.dtype, start: int, count: int, says: str | None, said: str):
        self.page, self.stored, self.start, self.count, self.says, self.said = page, stored, start, count, says, said
        self.nbytes = page[0] * page[1] * stored.itemsize

    def kind(self) -> str:
        return f"{self.count} page{'s' * (self.count != 1)} of {self.page[0]} x {self.page[1]} (y, x) " \
               f"{self.stored.newbyteorder('=').name}"


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _is_tiff(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith((".tif", ".tiff"))


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never a file of the dataset."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFFs by name pattern (every number written as #), each with how many
    files it stands for, their uncompressed sizes and one name in full."""
    files = [i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)]
    kinds: dict[str, list[zipfile.ZipInfo]] = {}
    for i in sorted((i for i in files if _is_tiff(i.filename)), key=lambda i: i.filename):
        kinds.setdefault(re.sub(r"\d+", "#", i.filename), []).append(i)
    if not kinds:
        return f"no .tif or .tiff file among its {len(files)} files"
    shown = []
    for pattern, infos in kinds.items():
        lo, hi = min(i.file_size for i in infos), max(i.file_size for i in infos)
        size = f"{lo:,} B" if lo == hi else f"{lo:,} to {hi:,} B"
        shown.append(f"{pattern!r} ({len(infos)} file{'s' * (len(infos) > 1)}, {size}, e.g. {infos[0].filename!r})"
                     if pattern != infos[0].filename else f"{pattern!r} ({size})")
    others = len(files) - sum(len(v) for v in kinds.values())
    return (f"{sum(len(v) for v in kinds.values())} TIFF files, by name with every number as #: {_quote(shown)}"
            + (f"; and {others} other file{'s' * (others > 1)}" if others else ""))


def _split(url: str) -> tuple[str, str]:
    """(zip url, member name) of `<zip url>::<member>`, split as `io` splits it."""
    path = url.find("/", url.find("://") + 3)       # "::" in the path, not in an IPv6 host
    at = url.find("::", path) if path >= 0 else -1
    if at < 0 or not url[at + 2:]:
        raise ValueError(f"{NAME} reads members of a zip: {USAGE}; got {url}")
    return url[:at], url[at + 2:]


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
        raise ValueError(f"{url} is not a zip ({e}); {USAGE}") from None
    except BaseException:
        base.close()
        raise
    return base, z


def _member(z: zipfile.ZipFile, url: str, member: str) -> zipfile.ZipInfo:
    """The file of that name in the zip; a name it does not hold raises with the names it does."""
    info = z.NameToInfo.get(member)
    if info is None or info.is_dir():
        raise ValueError(f"{member!r} is not a file in {url}; a url names one member in full (no glob). "
                         f"The zip holds {_offers(z)}")
    return info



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


def _first_ifd(fh: BinaryIO, where: str) -> int:
    """The offset of the file's first IFD, from its first 16 bytes."""
    fh.seek(0)
    lead = fh.read(16)
    order = {b"II": "<", b"MM": ">"}.get(lead[:2])
    magic = struct.unpack(order + "H", lead[2:4])[0] if order and len(lead) == 16 else 0
    if magic == 42:
        return struct.unpack(order + "I", lead[4:8])[0]
    if magic == 43:
        return struct.unpack(order + "Q", lead[8:16])[0]
    raise ValueError(f"{where} is not a TIFF file (it starts with {lead[:4]!r})")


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
    """The shape that tifffile wrote into a first page's description (`{"shape": [20000, 128, 88]}`), else []."""
    try:
        said = json.loads(description).get("shape") if description.startswith("{") else None
    except (ValueError, AttributeError):
        return []
    return list(said) if isinstance(said, list) and all(type(n) is int for n in said) else []


def _head(fh: BinaryIO, info: zipfile.ZipInfo, where: str) -> _Head:
    """What the first IFD of the TIFF in `fh` says, and whether it is a file this snippet reads: single-channel
    uncompressed pages that follow each other from the first strip, the other IFDs (if any) behind them. Only
    the head of the file is read."""
    at = _first_ifd(fh, where)
    if at > NEAR:
        raise ValueError(f"{where}: its first IFD is at byte {at:,} of {info.file_size:,}, behind its pixels: "
                         "reading it would inflate the member that far. This snippet reads files that start with "
                         "their first IFD, the pages behind it")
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
                             "(grey) pages")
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
                             "which this snippet does not read")
        follows = _next_ifd(fh, tif, first.offset)
        room = info.file_size - start
        if tif.is_imagej:
            # ImageJ reads its own stacks from the first IFD and the description: `images` pages follow each
            # other from the first strip. A stack of over 4 GB has no other IFD; a smaller one has them behind
            # the pixels, where reading them would inflate the whole member.
            meta = tif.imagej_metadata or {}
            count, frames, slices, channels = (int(meta.get(k, 1)) for k in ("images", "frames", "slices", "channels"))
            said = "ImageJ " + " ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in meta)
            if channels > 1:
                raise ValueError(f"{where} is a stack of several channels ({said}); this snippet reads "
                                 "single-channel files")
            if frames > 1 and slices > 1:
                raise ValueError(f"{where} is a hyperstack of time points and planes ({said}); this snippet reads "
                                 "files whose pages are one series")
            if count < 1 or ("frames" in meta or "slices" in meta) and frames * slices != count:
                raise ValueError(f"{where}: its header contradicts itself ({said})")
            if count * nbytes > room or 0 < follows < start + count * nbytes:
                raise ValueError(f"{where}: {said}, each {nbytes:,} B, do not lie in one run behind byte {start} "
                                 f"(the file is {info.file_size:,} B and its second IFD is at byte {follows}); "
                                 "this snippet reads files whose pixels are one run")
            says = "t" if frames > 1 else "z" if slices > 1 else None
            return _Head(page, stored, start, count, says, said)
        shaped = _shape(first.description)
        lead = shaped[:-2] if tuple(shaped[-2:]) == page else shaped[:-3] if (
            tuple(shaped[-3:-1]) == page and shaped[-1] == 1) else []
        said = f"tifffile description shape {shaped}, which names no axes" if shaped else (
            "a plain multi-page TIFF, which names no axes")
        if sum(n > 1 for n in lead) > 1:
            raise ValueError(f"{where}: {said}, more than one axis before y and x; this snippet reads files "
                             "whose pages are one series")
        if follows == 0:        # one IFD: one page, or a series whose planes are counted in the description alone
            count = int(np.prod(lead)) if lead else 1
            if count < 1 or count * nbytes > room or room - count * nbytes >= nbytes:
                raise ValueError(f"{where} has one IFD for a page of {nbytes:,} B and {room:,} B from its first "
                                 f"strip on ({said}): how many pages it holds is not said")
            return _Head(page, stored, start, count, None, said)
        least = 36 if tif.is_bigtiff else 18        # the bytes of an IFD of one tag
        count, odd = divmod(follows - start, nbytes) if follows > start else (0, 0)
        if count < 2 or odd >= min(nbytes, 16) or info.file_size - follows < (count - 1) * least or (
                lead and int(np.prod(lead)) != count):
            raise ValueError(f"{where}: its first page's pixels are {nbytes:,} B from byte {start} and its second "
                             f"IFD is at byte {follows} of {info.file_size:,} ({said}): the pages do not follow "
                             "each other from the first strip with the other IFDs behind them (an IFD before each "
                             "page, or pages apart); this snippet reads files whose pixels are one run")
        return _Head(page, stored, start, count, None, said)
    finally:
        tif.close()


def _pick(axis: str, n: int, index: object, array: object) -> tuple[list[int], bool]:
    """(the indices along an axis, whether the axis stays in the result)."""
    if isinstance(index, slice):
        return list(range(n)[index]), True
    try:
        return [range(n)[int(index)]], False
    except (IndexError, TypeError, ValueError):
        raise IndexError(f"{axis} {index!r} is outside this array: {axis} can be 0 to {n - 1}; axes "
                         f"{array.axes}, shape {list(array.shape)}") from None


def _check(region: dict[str, int | slice], axes: str) -> None:
    extra = sorted(set(region) - set(axes))
    if extra:
        raise ValueError(f"a region of this array names {', '.join(axes)}; got {extra}")


def _plan(head: _Head, params: dict, where: str) -> int | None:
    """What the binding says the file's pages are: None for `pages: t` (every page a frame, tyx), else the one
    page that is presented as a yx plane. A file of several pages needs one of the two params, whatever its
    header calls them; one that does not fit raises with what the file holds and the choices."""
    pages, page, n = params.get("pages"), params.get("page"), head.count
    last = f"0 to {n - 1}" if n > 1 else "0, its only page"
    holds = f"{where}: {head.kind()}, {head.said}"
    choices = (f"pages: t (every page is a frame of one time-lapse, in the order the frames were taken: tyx "
               f"[{n}, {head.page[0]}, {head.page[1]}], frame i being page i) or page: k, k being {last} (that one "
               f"page as a yx plane [{head.page[0]}, {head.page[1]}], for a stack whose pages are not time, such as "
               "repeated acquisitions of one fixed field of view)")
    if pages is not None and page is not None:
        raise ValueError(f"params.pages and params.page are both set; a binding sets one of them: {choices}. {holds}")
    if pages is not None:
        if pages != "t":
            raise ValueError(f"params.pages is {pages!r}; it can only be 't' or left out. The choices: {choices}. "
                             f"{holds}")
        return None
    if page is not None:
        if type(page) is not int or not 0 <= page < n:
            raise ValueError(f"params.page is {page!r}; it is a whole number, {last}. The choices: {choices}. {holds}")
        return page
    if n == 1:
        return 0
    called = {"t": "calls its pages frames", "z": "calls its pages slices"}.get(head.says, "names no axes")
    raise ValueError(f"neither params.pages nor params.page is set, and the file has {n} pages. {holds}. The header "
                     f"{called}, and this snippet does not take what the pages are from the header: the binding "
                     f"says it, from the record's documents. Set {choices}")


class _Pages:
    """Pages of one TIFF: all of them as tyx (frame i is page i), or the one page `only` as yx."""

    voxel_size_nm = None    # none is reported: see the README

    def __init__(self, base: BinaryIO, fh: BinaryIO, info: zipfile.ZipInfo, head: _Head, only: int | None, where: str):
        self._base, self._fh, self._size, self._head = base, fh, info.file_size, head
        self._only, self._where = only, where
        self._lock = threading.Lock()
        self.axes = "tyx" if only is None else "yx"
        self.shape = (head.count, *head.page) if only is None else head.page
        self.dtype = head.stored.newbyteorder("=")
        # a stored member is read by range, the rows a box covers; a deflated one costs the way to its page
        self.access = "plane" if isinstance(fh, _Inflated) else "chunk"

    def __del__(self):          # the harness never closes arrays; the zip's handle goes with the array
        base = getattr(self, "_base", None)
        if base is not None:
            base.close()

    def _rows(self, page: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of page `page`."""
        m, fh = self._head, self._fh
        row = m.page[1] * m.stored.itemsize
        fh.seek(m.start + page * m.nbytes + lo * row)
        data = fh.read((hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise OSError(f"{self._where}: page {page} ends after {len(data)} of {(hi - lo) * row} bytes")
        end = m.start + m.count * m.nbytes
        if isinstance(fh, _Inflated) and page == m.count - 1 and hi == m.page[0] and self._size - end <= TAIL:
            fh.finish()         # the end of the last page: what is behind it is little, and the CRC is at its end
        return np.frombuffer(data, m.stored).reshape(hi - lo, m.page[1])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _check(region, self.axes)
        ny, nx = self.shape[-2:]
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        patch = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        if self._only is None:
            ts, keep = _pick("t", self.shape[0], region.get("t", slice(None)), self)
        else:
            ts, keep = [self._only], False
        outer = (len(ts),) if keep else ()
        if not ts or np.size(ys) == 0:
            return np.empty(outer + patch, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        out = np.empty((len(ts),) + patch, self.dtype)
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for j, t in enumerate(ts):
                out[j] = self._rows(t, lo, hi)[ys - lo][..., xs]
        return out.reshape(outer + patch)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME}: {USAGE}; got {len(src.urls)} urls: {_quote(list(src.urls)) or 'none'}")
    url, member = _split(src.urls[0])
    base, z = _open_zip(url, io)
    try:
        info = _member(z, url, member)
        where = f"{url}::{info.filename}"
        if not _is_tiff(info.filename):
            raise ValueError(f"{where} is not named .tif or .tiff; {USAGE}. The zip holds {_offers(z)}")
        fh = _stream(base, info, where)
        head = _head(fh, info, where)
        return _Pages(base, fh, info, head, _plan(head, src.params, where), where)
    except BaseException:
        base.close()
        raise
