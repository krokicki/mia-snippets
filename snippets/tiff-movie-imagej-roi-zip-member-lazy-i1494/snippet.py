"""A movie kept as one multi-page TIFF that is a member of a zip, usually deflated, as ONE array with a `t`
axis (tyx), and the ImageJ ROI zip that lies beside it in the same zip as an instance label on every frame of
that movie (tyx).

- raw: `urls: [<zip url>::<movie>.tif]`. Frame i is page i of the file.
- label: `urls: [<zip url>::<rois>.zip, <zip url>::<movie>.tif]`. The ROI zip is a RoiSet (one .roi per object);
  each outline is filled on the movie's yx grid and the same plane is presented at every t, so the label has the
  extent of its raw. The TIFF gives the grid and the frame count from its first IFD; none of its pixels are read.

The TIFF is single-channel and uncompressed, its pages one run from the first strip (as tifffile and ImageJ write
a stack), which is checked from its first IFD and its size in the zip's directory, never assumed. A deflated
member has no place to start reading but its beginning, so nothing is staged and nothing is inflated that a read
does not need: opening reads the zip's directory and the first block of the member's deflate stream, and a read
inflates the member up to the rows it wants, through a seekable inflater that keeps a copy of its state every
few MiB, so a later read starts from the state before it. See README.md."""
import io as stdio
import json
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

NAME = "tiff-movie-imagej-roi-zip-member-lazy-i1494"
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
ROIS = 1 << 24      # the largest ROI zip that is read (its size in the outer zip's directory)
SHOWN = 40          # names quoted in an error that lists what a zip holds
METHODS = {zipfile.ZIP_STORED: "stored", zipfile.ZIP_DEFLATED: "deflate", 9: "deflate64", 12: "bzip2",
           14: "lzma", 93: "zstd", 95: "xz", 99: "AES-encrypted"}
ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
OUTLINES = (0, 7, 8)    # the types stored as one closed list of vertices
SUB_PIXEL = 128         # header option bit: float coordinates follow the int16 ones
USAGE = ("a raw is one url, `<zip url>::<movie>.tif`; a label is two urls of the same zip, "
         "`<zip url>::<rois>.zip` (the ImageJ ROI zip) and `<zip url>::<movie>.tif` (the movie it was drawn for)")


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


def _is_zip(name: str) -> bool:
    return name.rpartition("/")[2].lower().endswith(".zip")


def _sidecar(name: str) -> bool:
    """A macOS resource fork (`__MACOSX/...`, `._x.tif`): never a file of the dataset."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _offers(z: zipfile.ZipFile) -> str:
    """What a zip holds, for an error: its TIFFs and its zips by name, with their uncompressed sizes."""
    files = sorted((i for i in z.infolist() if not i.is_dir() and not _sidecar(i.filename)), key=lambda i: i.filename)
    tiffs = [f"{i.filename!r} ({i.file_size:,} B)" for i in files if _is_tiff(i.filename)]
    zips = [f"{i.filename!r} ({i.file_size:,} B)" for i in files if _is_zip(i.filename)]
    others = len(files) - len(tiffs) - len(zips)
    out = f"its {len(tiffs)} TIFF files: {_quote(tiffs)}" if tiffs else "it holds no .tif or .tiff file"
    out += f"; its {len(zips)} .zip files: {_quote(zips)}" if zips else "; it holds no .zip file"
    return out + (f"; and {others} other file{'s' * (others > 1)}" if others else "")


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
        raise ValueError(f"{member!r} is not a file in {url}; a url names one member in full (no glob). {_offers(z)}")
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
                                 "single-channel movies")
            if frames > 1 and slices > 1:
                raise ValueError(f"{where} is a hyperstack of time points and planes ({said}); this snippet reads "
                                 "movies whose pages are the frames")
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
            raise ValueError(f"{where}: {said}, more than one axis before y and x; this snippet reads movies whose "
                             "pages are the frames")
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


def _frames(head: _Head, pages: object, where: str) -> None:
    """Refuse a file whose pages nobody calls frames: the header (ImageJ frames=N) or the binding (pages: t)."""
    if pages not in (None, "t"):
        raise ValueError(f"params.pages is {pages!r}; it can only be 't' (every page of the TIFF is a frame of the "
                         f"movie, in page order) or left out. {where}: {head.kind()}, {head.said}")
    if pages is None and head.says != "t":
        why = "calls its pages slices, not frames" if head.says == "z" else "does not say what its pages are"
        raise ValueError(f"params.pages is not set, and {where} {why}: {head.kind()}, {head.said}. This snippet "
                         "presents a movie, tyx with page i as frame i: set pages: t where the record says the pages "
                         "are the frames of one movie in the order they were taken (dimensionality 2D+t, axes tyx). "
                         "A file whose pages are the planes of a stack is not for this snippet")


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


class _Movie:
    """The pages of one TIFF as tyx: frame i is page i."""

    axes = "tyx"
    access = "plane"        # a read costs the way to its frame; the rows of a frame cost nothing more
    voxel_size_nm = None    # none is reported: see the README

    def __init__(self, base: BinaryIO, fh: BinaryIO, info: zipfile.ZipInfo, head: _Head, where: str):
        self._base, self._fh, self._size, self._head, self._where = base, fh, info.file_size, head, where
        self._lock = threading.Lock()
        self.shape = (head.count, *head.page)
        self.dtype = head.stored.newbyteorder("=")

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
        nt, ny, nx = self.shape
        ys = np.arange(ny)[region.get("y", slice(None))]
        xs = region.get("x", slice(None))
        patch = np.empty((ny, nx), bool)[region.get("y", slice(None)), xs].shape
        ts, keep = _pick("t", nt, region.get("t", slice(None)), self)
        outer = (len(ts),) if keep else ()
        if not ts or np.size(ys) == 0:
            return np.empty(outer + patch, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        out = np.empty((len(ts),) + patch, self.dtype)
        with self._lock:        # the zip has one place, and a deflated member one cursor
            for j, t in enumerate(ts):
                out[j] = self._rows(t, lo, hi)[ys - lo][..., xs]
        return out.reshape(outer + patch)


def _outline(b: bytes, name: str) -> tuple[np.ndarray, np.ndarray]:
    """The vertices (xs, ys) of one .roi that holds a polygon, freehand or traced outline or a plain rectangle,
    in ImageJ's image coordinates (an integer is a pixel corner)."""
    if len(b) < 64 or b[:4] != b"Iout":
        raise ValueError(f"{name}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, bottom, right, n = struct.unpack_from(">hhhhH", b, 8)
    shapes, = struct.unpack_from(">i", b, 36)       # a composite ROI keeps its paths behind a rectangle's header
    subtype, options, _, arc = struct.unpack_from(">hhhh", b, 48)
    floats = bool(options & SUB_PIXEL) and version >= 222
    if kind == 1 and subtype == 0 and shapes == 0 and arc == 0:
        if floats and version >= 223:
            x, y, w, h = struct.unpack_from(">4f", b, 18)
            left, top, right, bottom = x, y, x + w, y + h
        return np.array([left, right, right, left], "f8"), np.array([top, top, bottom, bottom], "f8")
    if kind not in OUTLINES or subtype != 0:
        what = "composite (several paths)" if kind == 1 and shapes else ROI_TYPES.get(kind, f"type {kind}")
        raise ValueError(f"{name}: an ROI of type {what}, subtype {subtype}, is not read; polygon, freehand and "
                         "traced outlines and plain rectangles are")
    if n < 3:
        raise ValueError(f"{name}: an outline of {n} points has no interior")
    if len(b) < 64 + (12 if floats else 4) * n:
        raise ValueError(f"{name}: {len(b)} bytes are too few for {n} points"
                         + (" with sub-pixel coordinates" if floats else ""))
    if floats:                                                  # n int16 x, n int16 y, then n float x, n float y
        xy = np.frombuffer(b, ">f4", 2 * n, 64 + 4 * n).astype("f8")
        return xy[:n], xy[n:]
    xy = np.frombuffer(b, ">i2", 2 * n, 64).astype("f8")         # int16 offsets from the bounding box corner
    return xy[:n] + left, xy[n:] + top


def _fill(xs: np.ndarray, ys: np.ndarray) -> tuple[int, int, np.ndarray]:
    """A closed outline as (y, x, mask), y and x being the image position of mask[0, 0]. An integer coordinate is
    a pixel corner, and the mask is the pixels whose centres the outline encloses (even-odd rule)."""
    y0, x0 = int(np.floor(ys.min())), int(np.floor(xs.min()))
    h, w = int(np.ceil(ys.max())) - y0, int(np.ceil(xs.max())) - x0
    mask = np.zeros((max(h, 1), max(w, 1)), bool)
    xa, ya, xb, yb = xs, ys, np.roll(xs, -1), np.roll(ys, -1)
    # an edge crosses the rows r with min(ya, yb) <= r + 0.5 < max(ya, yb); every pixel of such a row whose centre
    # lies left of the crossing changes side, so a pixel is inside when an odd number of crossings lie right of it
    lo = np.ceil(np.minimum(ya, yb) - 0.5).astype(np.int64)
    count = np.ceil(np.maximum(ya, yb) - 0.5).astype(np.int64) - lo
    edge = np.repeat(np.arange(len(xs)), count)
    if edge.size:
        rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
        cross = xa[edge] + (xb[edge] - xa[edge]) * (rows + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
        left_of = np.clip(np.ceil(cross - 0.5).astype(np.int64) - x0, 0, mask.shape[1])   # columns left of it
        flips = np.zeros((mask.shape[0], mask.shape[1] + 1), np.int64)
        np.add.at(flips, (rows - y0, left_of), 1)
        right = flips.sum(1, keepdims=True) - np.cumsum(flips, 1)       # crossings right of each column
        mask = (right[:, :-1] % 2).astype(bool)
    return y0, x0, mask


def _outlines(base: BinaryIO, info: zipfile.ZipInfo, where: str, page: tuple[int, int],
              movie: str) -> list[tuple[int, np.ndarray, np.ndarray]]:
    """Every .roi of the ROI zip that is the member `info`, in the order of the ROI zip's directory, as
    (id, xs, ys). The ROI zip is small and is read whole, into memory."""
    if info.file_size > ROIS:
        raise ValueError(f"{where} is {info.file_size:,} B; an ImageJ ROI zip of over {ROIS:,} B is not read")
    fh = _stream(base, info, where)
    data = fh.read(info.file_size)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise OSError(f"{where}: {len(data)} bytes of CRC {zlib.crc32(data):08x}, its directory entry says "
                      f"{info.file_size} of {info.CRC:08x}")
    try:
        inner = zipfile.ZipFile(stdio.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ValueError(f"{where} is not a zip ({e}); the label's .zip url names an ImageJ ROI zip") from None
    with inner:
        members = [m for m in inner.infolist() if not m.is_dir() and m.filename.lower().endswith(".roi")
                   and not _sidecar(m.filename)]
        if not members:
            held = _quote([repr(m.filename) for m in inner.infolist()])
            raise ValueError(f"{where} holds no .roi file; it holds {len(inner.infolist())} members: {held}")
        outlines = [(i, *_outline(inner.read(m), f"{where}::{m.filename}")) for i, m in enumerate(members, 1)]
        for (i, xs, ys), m in zip(outlines, members):
            if xs.max() <= 0 or ys.max() <= 0 or xs.min() >= page[1] or ys.min() >= page[0]:
                raise ValueError(f"{where}::{m.filename} (ROI {i} of {len(members)}) spans x {xs.min():g} to "
                                 f"{xs.max():g}, y {ys.min():g} to {ys.max():g}, outside the {page[0]} x {page[1]} "
                                 f"(y, x) frames of {movie}; is this the movie the ROIs were drawn for?")
    return outlines


class _Rois:
    """Pixel (y, x) of every frame holds the 1-based position, in the ROI zip's directory, of the ROI that covers
    it; 0 where none does."""

    axes = "tyx"
    access = "plane"            # every outline is filled on the first read, whatever the region; nothing is fetched
    voxel_size_nm = None

    def __init__(self, outlines: list[tuple[int, np.ndarray, np.ndarray]], shape: tuple[int, int, int]):
        self._outlines, self._plane = outlines, None
        self._lock = threading.Lock()
        self.count = len(outlines)      # the ROIs of the zip: the ids are 1 to count
        self.shape = shape
        self.dtype = np.dtype("uint16" if self.count <= 65535 else "uint32")

    def _filled(self) -> np.ndarray:
        """The one yx plane that every frame shows."""
        with self._lock:
            if self._plane is None:
                ny, nx = self.shape[1:]
                plane = np.zeros((ny, nx), self.dtype)
                for i, xs, ys in self._outlines:    # in zip order: where two ROIs overlap, the later one is kept
                    y, x, mask = _fill(xs, ys)
                    a0, a1, b0, b1 = max(y, 0), min(y + mask.shape[0], ny), max(x, 0), min(x + mask.shape[1], nx)
                    if a0 < a1 and b0 < b1:
                        plane[a0:a1, b0:b1][mask[a0 - y:a1 - y, b0 - x:b1 - x]] = i
                self._plane = plane
            return self._plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        _check(region, self.axes)
        ts, keep = _pick("t", self.shape[0], region.get("t", slice(None)), self)
        patch = self._filled()[region.get("y", slice(None)), region.get("x", slice(None))]
        if not keep:
            return np.array(patch)
        return np.repeat(patch[None], len(ts), axis=0)


def open_array(src: Source, io: IO) -> Array:
    split = [_split(u) for u in src.urls]
    members = [m for _, m in split]
    tiffs, rois = [m for m in members if _is_tiff(m)], [m for m in members if _is_zip(m)]
    if len(tiffs) != 1 or len(rois) != len(members) - 1 or len(rois) > 1:
        raise ValueError(f"{NAME}: {USAGE}; got {len(members)} url{'s' * (len(members) != 1)} naming "
                         f"{_quote([repr(m) for m in members]) or 'nothing'}")
    url = split[0][0]
    if any(z != url for z, _ in split):
        raise ValueError(f"{NAME} reads a movie and its ROI zip from one zip; the urls name several: "
                         f"{_quote(sorted({z for z, _ in split}))}")
    base, z = _open_zip(url, io)
    try:
        info = _member(z, url, tiffs[0])
        where = f"{url}::{info.filename}"
        fh = _stream(base, info, where)
        head = _head(fh, info, where)
        _frames(head, src.params.get("pages"), where)
        if not rois:
            return _Movie(base, fh, info, head, where)
        roi = _member(z, url, rois[0])
        outlines = _outlines(base, roi, f"{url}::{roi.filename}", head.page, where)
    except BaseException:
        base.close()
        raise
    base.close()        # a label holds its outlines and reads nothing more
    return _Rois(outlines, (head.count, *head.page))
