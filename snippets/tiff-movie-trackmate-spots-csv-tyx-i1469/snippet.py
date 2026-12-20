"""A single-channel TIFF movie as one array with a time axis (tyx, every frame), and, as its label form, the
spots of a TrackMate spots table marked on the frames of that movie (tyx, every frame).

Written for the CellTracksColab breast cancer dataset (Zenodo 11282716): ImageJ movies, images=86 frames=86,
1024 x 1024 uint16 (nuclei) or uint8 (monolayer edge masks), each a deflated member of a zip, and for half of
them a TrackMate spots table (`<movie stem>-spots.csv`): one row per detected nucleus per frame, with its track.

Urls decide the form:

- one movie (.tif, .tiff): its pixels as stored, frame i being page i of the file;
- one spots table (.csv) and its movie: a label on the movie's grid. Frame t holds the rows with FRAME == t,
  each at the pixel its position rounds to (or as a disc of its RADIUS), with TRACK_ID + 1. A frame without a
  row is empty. Of the movie only the header is read.

A deflated zip member is inflated where it lies in the zip, forwards and only as far as the frame a read asks
for, with inflater states kept along the way: it is never staged whole and no frame is inflated twice over from
the member's beginning."""
from __future__ import annotations

import csv
import io as stdio
import math
import operator
import struct
import threading
import zipfile
import zlib
from bisect import bisect_right
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-movie-trackmate-spots-csv-tyx-i1469"
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "mm": 1e6}                      # ImageJ's escaped form
PIXEL = ("pixel", "pixels", "px")
MARKS = ("point", "disc")
UNTRACKED = ("skip",)
COLUMNS = ("TRACK_ID", "POSITION_X", "POSITION_Y", "FRAME")
HEADER_LINES = 4         # TrackMate writes four: column ids, names, short names, units
TABLE_MAX = 256 << 20    # bytes of the largest table read (the tested ones are 5 to 9 MB)
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS_KEPT = 256    # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
SLACK = 1024        # bytes allowed for the extra field of a member's local header, which the directory does not give
SHOWN = 12          # entries of a list that an error spells out


# ---------------------------------------------------------------------------------------------------------------
# a deflated zip member, read where it lies
# ---------------------------------------------------------------------------------------------------------------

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
    copy of the kept state before it, so a frame costs the way to it once in a job. The first pass to reach the
    member's end checks its length and CRC against the zip's directory entry (`finish` goes there).

    The packed bytes are `packed` bytes of `base` from `where`. A member of at most one request (PIECE) is asked
    for whole. A longer one is asked for as far as the inflated offset a read ends at is expected to need it
    (`aim`), by the member's own ratio and a little more: `io` turns a long read into range requests of 8 MiB,
    four at a time, where reads of the inflater's own size would each be a request of 1 MiB."""

    def __init__(self, base: BinaryIO, where: int, packed: int, size: int, crc: int, name: str):
        self._base, self._where, self._packed, self._size, self._want, self._name = base, where, packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS_KEPT))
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
            if self._packed <= PIECE:
                want = left
            elif c.fed >= self._far:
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
        if len(held) > GRID and self._packed > PIECE:   # a long read is not kept: what the cursor has not had, if little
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

    def close(self) -> None:
        if not self.closed:
            self._base.close()
        super().close()

    def finish(self) -> None:
        """Inflate what is left behind the place of the last read, when no pass has been there: the member's
        length and CRC are checked at its end."""
        while self._summed < self._size and self._pos < self._size:
            self.read(BLOCK)


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) of `<zip>::<member>`, as `io` splits it ("::" in the path, not in an IPv6 host)."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _file_name(url: str) -> str:
    """The file's name: of the member for `<zip>::<member>`, else of the url's path (no query)."""
    zip_url, member = _split(url)
    path = member if member is not None else zip_url.split("#", 1)[0].split("?", 1)[0]
    return path.rstrip("/").rsplit("/", 1)[-1]


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _members(io: IO, zip_url: str, member: str) -> str:
    """What a zip offers in place of a member it does not have, for an error: the members of the same kind, those
    in the member's folder first."""
    kind = "." + member.rsplit(".", 1)[-1].lower() if "." in member else ""
    names = sorted(n for n in io.list(zip_url) if n.lower().endswith(kind) and not n.endswith("/"))
    if not names:
        return f"it holds no {kind or 'such'} member"
    folder = member.rsplit("/", 1)[0] + "/" if "/" in member else ""
    names.sort(key=lambda n: not n.startswith(folder))
    return f"its {len(names)} {kind} members are: {_some([repr(n) for n in names])}"


def _inflated(base: BinaryIO, member: str, url: str) -> BinaryIO | None:
    """The deflated member `member` of the zip in `base` as a seekable file that is inflated as it is read; None
    for a member this cannot read (not deflate, or encrypted), which is then staged whole."""
    buffered = stdio.BufferedReader(base, GRID)     # one buffer of a block serves zipfile's small reads
    try:
        info = zipfile.ZipFile(buffered).NameToInfo.get(member)
    finally:
        buffered.detach()                           # the member is read from `base` itself, in long reads
    if info is None or info.compress_type != zipfile.ZIP_DEFLATED or info.flag_bits & 1:
        return None
    base.seek(info.header_offset)                   # a member of one request comes with its header, in that request
    span = 30 + (len(info.filename.encode()) + SLACK + info.compress_size if info.compress_size <= PIECE else 0)
    head = base.read(span)[:30]
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{url}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    return _Inflated(base, data, info.compress_size, info.file_size, info.CRC, member)


def _open(url: str, io: IO) -> tuple[BinaryIO, str]:
    """(the file's bytes as a seekable file, what a read of it costs). A plain file and a stored member are read
    by range; a deflated member is inflated in place, through range reads of the zip; only a file whose server
    gives no ranges is staged whole."""
    zip_url, member = _split(url)
    try:
        return io.open(url), "plane"
    except KeyError:
        if member is None:
            raise
        raise ValueError(f"{zip_url} has no member {member!r}; {_members(io, zip_url, member)}") from None
    except NeedsFetch:
        pass
    if member is not None:
        try:
            base = io.open(zip_url)
        except NeedsFetch:
            base = None
        if base is not None:
            fh = _inflated(base, member, url)
            if fh is not None:
                return fh, "plane"
            base.close()
    return open(io.fetch(url), "rb"), "file"


# ---------------------------------------------------------------------------------------------------------------
# the movie
# ---------------------------------------------------------------------------------------------------------------

def _span(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run lo..hi-1 that `key` needs of an axis of n, and `key` as an index into that run."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, hi = min(idx[0], idx[-1]), max(idx[0], idx[-1]) + 1
        stop = idx.stop - lo
        return lo, hi, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


def _frames(region: dict[str, int | slice], n: int) -> tuple[list[int], bool]:
    """The frames a region asks for and whether it asks for one by index (the harness always does)."""
    if set(region) - set("tyx"):
        raise ValueError(f"region {sorted(region)} names axes the array (tyx) does not have")
    t = region.get("t", slice(None))
    if isinstance(t, slice):
        return list(range(n)[t]), False
    i = operator.index(t)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"frame {t} is not one of the movie's {n} (0..{n - 1})")
    return [i], True


def _next_ifd(fh: BinaryIO, tif: tifffile.TiffFile, offset: int) -> int:
    """The offset of the IFD that follows the one at `offset` (0: none), from its own last word."""
    order = "<" if tif.byteorder == "<" else ">"
    count, entry, word = ("Q", 20, "Q") if tif.is_bigtiff else ("H", 12, "I")   # entry count, entry bytes, offset
    fh.seek(offset)
    n = struct.unpack(order + count, fh.read(struct.calcsize(count)))[0]
    fh.seek(offset + struct.calcsize(count) + entry * n)
    return struct.unpack(order + word, fh.read(struct.calcsize(word)))[0]


def _run(page: tifffile.TiffPage, nbytes: int) -> int | None:
    """Where a page's pixels begin in the file when they lie there as one uncompressed run of `nbytes` bytes, rows
    one after the other, else None. Byte order aside."""
    if not page.is_final or page.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    return int(offsets[0])


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a single-sample page whose strips can be decoded one by one, each a run of whole rows:
    not tiled, every strip present, and no JPEG (its strips need the page's tables). None for any other page,
    which is decoded whole."""
    if page.is_tiled or page.dtype is None or page.imagedepth != 1 or page.compression in JPEG:
        return None
    if page.samplesperpixel != 1 or page.shape[0] != page.imagelength or len(page.shape) != 2:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def _count(meta: dict, key: str) -> int:
    value = meta.get(key, 1)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else 1


class _Movie:
    """A single-channel TIFF movie as tyx: frame t is the t-th page of the file (ImageJ), or index t of the time
    axis of its first series (an OME-TIFF)."""
    axes = "tyx"

    def __init__(self, fh: BinaryIO, access: str, url: str, pages_are_frames: bool):
        self._fh, self.access, self.url = fh, access, url
        self._lock = threading.Lock()       # the file has one place, and a deflated member one cursor
        fh.seek(0)                          # tifffile takes the stream's place for the start of the file
        try:
            self.tif = tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e})") from None
        first = tif.pages.first
        page = f"pages of {tuple(first.shape)} (tifffile {first.axes!r}), {first.dtype}"
        if first.dtype is None or len(first.shape) != 2 or first.samplesperpixel != 1:
            raise ValueError(f"{url}: {page}: {NAME} reads single-sample (grey) pages, one per frame")
        self._series = None                 # the pages of a file that is not ImageJ's
        if tif.is_imagej:
            meta = tif.imagej_metadata or {}
            images = _count(meta, "images")
            t, z, c = _count(meta, "frames"), _count(meta, "slices"), _count(meta, "channels")
            said = f"ImageJ header images={images} frames={t} slices={z} channels={c}, {page}"
            if t * z * c == 1 and images > 1:
                z = images                  # a stack whose header names no axis: slices, as ImageJ opens it
            if t * z * c != images:
                raise ValueError(f"{url}: {said}: frames x slices x channels is not the number of images, so the "
                                 "header does not say which page is which")
            if c > 1 or (z > 1 and t > 1):
                raise ValueError(f"{url}: {said}: the file has a channel or z axis beside its frames; {NAME} reads "
                                 "a movie of one page per frame (tyx)")
            if z > 1 and not pages_are_frames:
                raise ValueError(f"{url}: {said}: the header calls the {images} pages slices (z), not frames. "
                                 "ImageJ writes that for any stack that was not saved as a time series; where the "
                                 "record's documents say the pages are frames in the order taken, set "
                                 "params.pages_are_frames: true (with the reason in the binding)")
            self.frames = images
        else:
            s = tif.series[0]
            keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
            axes = "".join(s.axes[i] for i in keep)
            said = (f"{'OME-TIFF' if tif.is_ome else 'TIFF without an ImageJ header'}, series 0 of "
                    f"{len(tif.series)}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(s.pages)} page(s), {page}")
            stack = len(axes) == 3 and axes[1:] == "YX" and len(s.pages) == s.shape[keep[0]]
            if axes == "YX":
                self.frames = 1
            elif stack and (axes[0] == "T" or pages_are_frames):
                self.frames = int(s.shape[keep[0]])
            elif stack:
                raise ValueError(f"{url}: {said}: the file does not say that its {len(s.pages)} pages are frames "
                                 f"(tifffile names the axis {axes[0]!r}). Where the record's documents say they are "
                                 "frames in the order taken, set params.pages_are_frames: true (with the reason in "
                                 "the binding)")
            else:
                raise ValueError(f"{url}: {said}: {NAME} reads a movie of one single-sample page per frame "
                                 "(tifffile axes TYX)")
            self._series = s
        self._ny, self._nx = (int(n) for n in first.shape)
        self.shape = (self.frames, self._ny, self._nx)
        self.dtype = np.dtype(first.dtype).newbyteorder("=")
        self._disk = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        if self.dtype.kind not in "buif":
            raise ValueError(f"{url}: {said}: pages of type {self.dtype} are not read")
        self._row = self._nx * self._disk.itemsize          # bytes of one row of a page
        self._nbytes = self._ny * self._row
        # one run: every page's pixels follow the first page's, the other IFDs (if any) behind them, as ImageJ
        # writes a stack. Then no IFD but the first is needed. Any other file (compressed pages, an IFD before
        # each page, an OME-TIFF) is read page by page from the pages' own IFDs.
        self._start = _run(first, self._nbytes) if self._series is None else None
        if self._start is not None and self.frames > 1:
            follows, end = _next_ifd(fh, tif, first.offset), self._start + self.frames * self._nbytes
            if end > tif.filehandle.size:
                raise ValueError(f"{url}: {said}, but the file's {tif.filehandle.size} bytes do not hold "
                                 f"{self.frames} pages of {self._nbytes} bytes from byte {self._start}")
            if 0 < follows < end:
                self._start = None
        self._pages: dict[int, tifffile.TiffPage] = {0: first}
        self.voxel_size_nm = _voxel_size(tif)

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()
        if hasattr(self, "_fh"):
            self._fh.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        frames, one = _frames(region, self.frames)
        rows, cols = region.get("y", slice(None)), region.get("x", slice(None))
        lo, hi, first = _span(rows, self._ny)
        if not frames or hi <= lo:      # nothing is asked for: the shape the selection has, nothing read
            shape = np.empty((self._ny, self._nx), bool)[rows, cols].shape
            return np.empty(shape if one else (len(frames),) + shape, self.dtype)
        with self._lock:
            planes = [self._rows(k, lo, hi, max(frames))[first][..., cols] for k in frames]
        return np.array(planes[0] if one else np.stack(planes), dtype=self.dtype)   # a copy, in the native order

    def _page(self, k: int) -> tifffile.TiffPage:
        """The page of frame k, from its own IFD (ImageJ: the chain of IFDs is followed as far as k)."""
        page = self._pages.get(k)
        if page is None:
            try:
                page = self._series.pages[k] if self._series is not None else self.tif.pages[k]
            except IndexError:
                page = None
            if page is None:
                raise ValueError(f"{self.url}: the file says it has {self.frames} frames, but frame {k} has no "
                                 "page in it")
            if isinstance(page, tifffile.TiffFrame):    # tifffile's short form of a page: its own IFD is read
                page = page.aspage()
            first = self._pages[0]
            if (page.shape, page.dtype) != (first.shape, first.dtype):
                raise ValueError(f"{self.url}: the page of frame {k} is {getattr(page, 'shape', None)} "
                                 f"{getattr(page, 'dtype', None)}, the first page {first.shape} {first.dtype}; the "
                                 "pages of a movie are alike")
            self._pages[k] = page
        return page

    def _bytes(self, k: int, start: int, lo: int, hi: int) -> np.ndarray:
        n = (hi - lo) * self._row
        self._fh.seek(start + lo * self._row)
        data = self._fh.read(n)
        if len(data) != n:
            raise OSError(f"{self.url}: frame {k} ends after {len(data)} of the {n} bytes of rows {lo}..{hi - 1}")
        return np.frombuffer(data, self._disk).reshape(hi - lo, self._nx)

    def _rows(self, k: int, lo: int, hi: int, last: int) -> np.ndarray:
        """Rows lo..hi-1 of frame k, whole in width, as stored; this read goes on as far as frame `last`."""
        fh = self._fh
        if self._start is not None:             # one run: the page's place follows from the first page's
            if isinstance(fh, _Inflated):
                fh.aim = self._start + last * self._nbytes + hi * self._row
            block = self._bytes(k, self._start + k * self._nbytes, lo, hi)
            if isinstance(fh, _Inflated) and k == self.frames - 1 and hi == self._ny:
                fh.finish()     # the end of the last page: the IFDs behind it are little, and the CRC is at their end
            return block
        page = self._page(k)
        start = _run(page, self._nbytes)
        if start is not None:                   # an uncompressed page behind its own IFD
            return self._bytes(k, start, lo, hi)
        rps = _strips(page)
        if rps is None:                         # tiled, JPEG, a missing strip: the page as tifffile decodes it
            return np.asarray(page.asarray()).reshape(self._ny, self._nx)[lo:hi]
        parts = []
        for i in range(lo // rps, (hi - 1) // rps + 1):
            fh.seek(page.dataoffsets[i])
            data = fh.read(page.databytecounts[i])
            if len(data) != page.databytecounts[i]:
                raise OSError(f"{self.url}: frame {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, self._ny - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self.url}: frame {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape(rows, self._nx))
        return np.concatenate(parts)[lo - lo // rps * rps:hi - lo // rps * rps]


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from OME PhysicalSizeY/X, else from ImageJ's unit and X/YResolution; None when the file says neither."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        image = tifffile.xml2dict(tif.ome_metadata).get("OME", {}).get("Image", {})
        pixels = (image[0] if isinstance(image, list) else image).get("Pixels", {})
        for a in "yx":
            v, unit = pixels.get(f"PhysicalSize{a.upper()}"), pixels.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    if not out and tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages.first.tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out if set(out) == {"y", "x"} else None


def _open_movie(url: str, io: IO, pages_are_frames: bool) -> _Movie:
    fh, access = _open(url, io)
    try:
        try:
            return _Movie(fh, access, url, pages_are_frames)
        except NeedsFetch:      # a server that ignores Range says so at the first read: the file is staged whole
            fh.close()
            fh = open(io.fetch(url), "rb")
            return _Movie(fh, "file", url, pages_are_frames)
    except BaseException:
        fh.close()
        raise


# ---------------------------------------------------------------------------------------------------------------
# the spots table
# ---------------------------------------------------------------------------------------------------------------

def _stem(name: str) -> str:
    """A movie's file name without .tif or .tiff, and without the .ome before it."""
    stem = name.rsplit(".", 1)[0]
    return stem[:-4] if stem.lower().endswith(".ome") else stem


def _runs(values: list[int]) -> str:
    """Sorted whole numbers as runs, '0..20' or '3, 7..9, ...', at most SHOWN of them."""
    runs: list[list[int]] = []
    for v in sorted(set(values)):
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    return _some([str(a) if a == b else f"{a}..{b}" for a, b in runs])


def _whole(text: str) -> int | None:
    """A whole number written as 41 or 41.0, else None."""
    try:
        v = float(text)
    except ValueError:
        return None
    return int(v) if math.isfinite(v) and v == math.floor(v) else None


def _number(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _table(url: str, io: IO) -> tuple[list[str], list[str] | None, list[tuple[int, list[str]]]]:
    """The table's column ids, the cells of its units line (None when it has none) and its rows as
    (line number, cells). The lines between the column ids and the first row whose FRAME is a whole number are
    header lines (TrackMate writes names, short names and units); the units line is the one that gives
    POSITION_X a unit in brackets."""
    fh, _ = _open(url, io)
    try:
        data = fh.read(TABLE_MAX + 1)
    except NeedsFetch:      # a server that ignores Range says so at the first read
        path = io.fetch(url)
        data = path.read_bytes() if path.stat().st_size <= TABLE_MAX else b" " * (TABLE_MAX + 1)
    finally:
        fh.close()
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: the table is larger than {TABLE_MAX} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:      # TrackMate on Windows writes the micro sign of '(µm)' in the platform's charset
        text = data.decode("latin-1")
    reader = csv.reader(text.splitlines())
    header: list[str] | None = None
    units: list[str] | None = None
    extra = 0      # header lines after the column ids
    rows: list[tuple[int, list[str]]] = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if header is None:
            header = cells
            if len(set(header)) != len(header):
                raise ValueError(f"{url}: the header names a column twice: {header}")
            missing = [c for c in COLUMNS if c not in header]
            if missing:
                other = ""
                if {"TRACK_START", "TRACK_STOP"} <= set(header):
                    other = ("; with TRACK_START and TRACK_STOP it is TrackMate's table of one row per track "
                             "(<movie>-tracks.csv), which has no position per frame: bind the spots table "
                             "(<movie>-spots.csv)")
                elif {"SPOT_SOURCE_ID", "SPOT_TARGET_ID"} <= set(header):
                    other = ("; with SPOT_SOURCE_ID and SPOT_TARGET_ID it is TrackMate's table of one row per link "
                             "(<movie>-edges.csv), which has no frame: bind the spots table (<movie>-spots.csv)")
                raise ValueError(f"{url}: not a TrackMate spots table: it has no column {missing}; its columns are "
                                 f"{header}{other}")
            frame, x = header.index("FRAME"), header.index("POSITION_X")
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        if not rows and _whole(cells[frame]) is None:
            extra += 1
            if extra >= HEADER_LINES:
                raise ValueError(f"{url}: line {reader.line_num} is neither a header line (TrackMate writes "
                                 f"{HEADER_LINES}: column ids, names, short names, units) nor a spot: its FRAME is "
                                 f"{cells[frame]!r}")
            if cells[x].startswith("(") and cells[x].endswith(")"):
                units = cells
            continue
        rows.append((reader.line_num, cells))
    if header is None:
        raise ValueError(f"{url}: the table is empty")
    return header, units, rows


def _pixel_size(table_url: str, movie: _Movie, params: dict, header: list[str], units: list[str] | None,
                columns: tuple[str, ...]) -> tuple[float, float, str, bool]:
    """The length of a pixel along y and x in the unit of the table's positions, where it is from, and whether
    the two files contradict each other: a units line that says pixels beside a movie that states a pixel size."""
    found = {}
    for c in columns:
        cell = units[header.index(c)] if units else ""
        found[c] = cell[1:-1].strip() or None if cell.startswith("(") and cell.endswith(")") else None
    said = ", ".join(f"{c} in {u!r}" if u else f"{c} without a unit" for c, u in found.items())
    calibration = (f"the movie says its pixels are {movie.voxel_size_nm} nm" if movie.voxel_size_nm else
                   "the movie states no pixel size")
    given, unit = params.get("pixel_size"), params.get("unit")
    if given is not None:
        return float(given), float(given), "params.pixel_size", False
    source = "params.unit"
    if unit is None:
        source = "the table's units line"
        if len(set(found.values())) != 1:
            raise ValueError(f"{table_url}: the units line gives the columns different units ({said}); set "
                             f"params.unit, the one unit they are in ('pixel' or one of {sorted(NM)}), or "
                             f"params.pixel_size, the length of one pixel in that unit; {calibration}")
        unit = found[columns[0]]
        if unit is None or (unit.lower() not in PIXEL and unit not in NM):
            raise ValueError(f"{table_url}: {'the table has no units line' if unit is None else f'the unit {unit!r} is not known'} "
                             f"({said}), so the positions cannot be turned into pixels; set params.unit ('pixel' "
                             f"or one of {sorted(NM)}: the movie's own pixel size is then used) or "
                             f"params.pixel_size, the length of one pixel in the unit of the positions; "
                             f"{calibration}")
    if unit.lower() in PIXEL:
        return 1.0, 1.0, source, params.get("unit") is None and movie.voxel_size_nm is not None
    if movie.voxel_size_nm is None:
        raise ValueError(f"{table_url}: the positions are in {unit!r} ({source}) and the movie {movie.url} states "
                         "no pixel size (no OME PhysicalSize and no ImageJ unit with X/YResolution); set "
                         f"params.pixel_size, the length of one pixel in {unit!r}")
    return movie.voxel_size_nm["y"] / NM[unit], movie.voxel_size_nm["x"] / NM[unit], source + " and the movie's pixel size", False


class _Spots:
    """The spots of every frame on the movie's grid, each at its pixel or as a disc of its radius."""
    axes = "tyx"
    access = "plane"     # a read costs no bytes: the table is held, and a region is painted from it

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, voxel_size_nm: dict[str, float] | None,
                 spots: dict[int, list[tuple[int, float, float, float, float]]], disc: bool):
        self.shape, self.dtype, self.voxel_size_nm = shape, dtype, voxel_size_nm
        self._by_frame = {t: sorted(s) for t, s in spots.items()}   # (value, y, x, radius y, radius x) in pixels
        self._disc = disc
        self.outside = 0     # spots whose centre has no pixel in the frame (set by _spots)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        frames, one = _frames(region, self.shape[0])
        y0, y1, rows = _span(region.get("y", slice(None)), self.shape[1])
        x0, x1, cols = _span(region.get("x", slice(None)), self.shape[2])
        planes = [self._paint(self._by_frame.get(t, []), y0, y1, x0, x1)[rows, cols] for t in frames]
        if one:
            return np.array(planes[0])
        shape = np.empty((y1 - y0, x1 - x0), bool)[rows, cols].shape
        return np.stack(planes) if planes else np.zeros((0,) + shape, self.dtype)

    def _paint(self, spots: list[tuple[int, float, float, float, float]], y0: int, y1: int, x0: int,
               x1: int) -> np.ndarray:
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not self._disc:
            for value, py, px, _, _ in reversed(spots):     # the lower id is painted last and stays
                r, c = math.floor(py + 0.5), math.floor(px + 0.5)
                if y0 <= r < y1 and x0 <= c < x1:
                    out[r - y0, c - x0] = value
            return out
        # discs: a pixel in reach of several spots takes the one whose position is nearest, the lower id of two
        # as near, whatever region is read
        best = np.full(out.shape, np.inf)
        for value, py, px, ry, rx in spots:
            a0, a1 = max(y0, math.ceil(py - ry)), min(y1, math.floor(py + ry) + 1)
            b0, b1 = max(x0, math.ceil(px - rx)), min(x1, math.floor(px + rx) + 1)
            r, c = math.floor(py + 0.5), math.floor(px + 0.5)       # the spot's own pixel is always marked
            if y0 <= r < y1 and x0 <= c < x1:
                a0, a1, b0, b1 = min(a0, r), max(a1, r + 1), min(b0, c), max(b1, c + 1)
            if a0 >= a1 or b0 >= b1:
                continue
            dy = (np.arange(a0, a1, dtype=np.float64) - py)[:, None]
            dx = (np.arange(b0, b1, dtype=np.float64) - px)[None, :]
            d = np.hypot(dy, dx)
            inside = (dy / ry) ** 2 + (dx / rx) ** 2 <= 1.0
            if a0 <= r < a1 and b0 <= c < b1:
                inside[r - a0, c - b0] = True
            window = (slice(a0 - y0, a1 - y0), slice(b0 - x0, b1 - x0))
            take = inside & (d < best[window])
            best[window][take] = d[take]
            out[window][take] = value
        return out


def _spots(table_url: str, movie: _Movie, io: IO, params: dict) -> _Spots:
    header, units, rows = _table(table_url, io)
    disc = params.get("mark", "point") == "disc"
    radii = "RADIUS" in header
    if disc and not radii:
        raise ValueError(f"{table_url}: params.mark 'disc' needs the column RADIUS, which the table does not have; "
                         f"its columns are {header}")
    at = {c: header.index(c) for c in COLUMNS + (("RADIUS",) if radii else ())}
    sy, sx, source, doubt = _pixel_size(table_url, movie, params, header, units,
                                 ("POSITION_X", "POSITION_Y") + (("RADIUS",) if disc else ()))
    name = _file_name(movie.url)
    if not rows:
        raise ValueError(f"{table_url}: the table has no spot (no row after its header lines)")

    # every row is checked: the table has to fit the movie as a whole
    spots: list[tuple[int, int | None, float, float, float, float]] = []    # frame, TRACK_ID, y, x, radii (pixels)
    bad_frames: list[str] = []
    for line, cells in rows:
        frame, x, y = _whole(cells[at["FRAME"]]), _number(cells[at["POSITION_X"]]), _number(cells[at["POSITION_Y"]])
        tid = _whole(cells[at["TRACK_ID"]]) if cells[at["TRACK_ID"]] else None
        radius = (_number(cells[at["RADIUS"]]) if disc or cells[at["RADIUS"]] else 0.0) if radii else 0.0
        if x is None or y is None or (cells[at["TRACK_ID"]] and (tid is None or tid < 0)):
            raise ValueError(f"{table_url}: line {line}: TRACK_ID must be a whole number from 0 (or empty, a spot "
                             "in no track) and POSITION_X, POSITION_Y finite numbers, got "
                             f"{[cells[at[c]] for c in ('TRACK_ID', 'POSITION_X', 'POSITION_Y')]}")
        if radius is None or radius < 0 or (disc and radius <= 0):
            raise ValueError(f"{table_url}: line {line}: RADIUS must be a positive number, got "
                             f"{cells[at['RADIUS']]!r}")
        if frame is None or not 0 <= frame < movie.frames:
            bad_frames.append(f"line {line}: {cells[at['FRAME']]}")
            continue
        spots.append((frame, tid, y / sy, x / sx, radius / sy, radius / sx))
    if bad_frames:
        raise ValueError(f"{table_url}: FRAME is read as the 0-based frame of the movie (a whole number, 0.."
                         f"{movie.frames - 1}), and {len(bad_frames)} of the {len(rows)} rows are not "
                         f"({_some(bad_frames)}). A table of another movie is not read")
    _, h, w = movie.shape
    if doubt:
        # TrackMate writes its positions in the unit of the image it ran on, so a table in pixels belongs to a
        # movie without a pixel size. Beside a movie that states one, one of the two files is not what it says
        # (the tested tables say pixels and hold µm), and positions in µm read as pixels fit the frame as well:
        # nothing would fail, and the marks would be off the objects. The binding says which unit it is.
        size = movie.voxel_size_nm
        xs, ys = [s[3] for s in spots], [s[2] for s in spots]
        raise ValueError(f"{table_url}: the units line says the positions are pixels, but the movie {name!r} states "
                         f"a pixel size ({size['y']:g} by {size['x']:g} nm, y by x), and TrackMate writes positions "
                         "in the unit of its image: one of the two is not what it says, and the binding has to say "
                         "which. Set params.unit: 'pixel' where the positions are pixels, or the unit they are in "
                         f"(one of {sorted(NM)}; the movie's pixel size then turns them into pixels). The table's "
                         f"POSITION_X spans {min(xs):g}..{max(xs):g} and POSITION_Y {min(ys):g}..{max(ys):g}; the "
                         f"frame is {w} by {h} pixels (x by y), which is {w * size['x'] / 1e3:g} by "
                         f"{h * size['y'] / 1e3:g} µm. Spots that reach across the frame in one reading and stop "
                         "short of it in the other point to the first; the snippet's README says how the unit was "
                         "measured on the pixels")
    # A spot is an object of the frame: its centre lies in the frame, or, for an object that the frame's edge
    # cuts, no further outside it than the spot's radius. A table whose spots lie further out is of another
    # movie or in another unit. Positions are never shifted or clipped: a centre outside the frame has no pixel.
    far = [s for s in spots if max(-0.5 - s[2] - s[4], s[2] - (h - 0.5) - s[4], -0.5 - s[3] - s[5],
                                   s[3] - (w - 0.5) - s[5]) > 0]
    pixels = [(math.floor(s[2] + 0.5), math.floor(s[3] + 0.5)) for s in spots]
    outside = sum(1 for r, c in pixels if not (0 <= r < h and 0 <= c < w))
    if far:
        ys, xs = [p[0] for p in pixels], [p[1] for p in pixels]
        raise ValueError(f"{table_url}: the spots do not fit the frame of {name!r}, {h} rows by {w} columns: with a "
                         f"pixel of {sy:g} by {sx:g} (y, x) in the unit of the positions (from {source}) the "
                         f"table's rows span {min(ys)}..{max(ys)} and its columns {min(xs)}..{max(xs)}; {outside} of "
                         f"the {len(spots)} spots have their centre outside the frame, {len(far)} of them further "
                         "than their RADIUS (the centre of an object that the frame's edge cuts may lie up to its "
                         "radius outside). A table of another movie, or positions in another unit "
                         "(params.unit, params.pixel_size), are not read; positions are not shifted or clipped")
    untracked = [s for s in spots if s[1] is None]
    if untracked and params.get("untracked") is None:
        raise ValueError(f"{table_url}: {len(untracked)} of the {len(spots)} spots have an empty TRACK_ID (spots in "
                         f"no track, on the frames {_runs([s[0] for s in untracked])}) and so no id to mark; set "
                         f"params.untracked to one of {list(UNTRACKED)} ('skip' leaves them out of the label)")
    tracked = [s for s in spots if s[1] is not None]
    if not tracked:
        raise ValueError(f"{table_url}: none of the {len(spots)} spots is in a track (every TRACK_ID is empty); "
                         "the label marks track ids")
    top = max(s[1] for s in tracked) + 1
    if top > 4294967295:
        raise ValueError(f"{table_url}: TRACK_ID {top - 1} does not fit a 32-bit label")
    by_frame: dict[int, list[tuple[int, float, float, float, float]]] = {}
    for frame, tid, y, x, ry, rx in tracked:
        by_frame.setdefault(frame, []).append((tid + 1, y, x, ry, rx))
    label = _Spots(movie.shape, np.dtype(np.uint16 if top <= 65535 else np.uint32), movie.voxel_size_nm, by_frame,
                   disc)
    label.outside = outside
    return label


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mark, untracked, unit, size = (params.get(k) for k in ("mark", "untracked", "unit", "pixel_size"))
    frames = params.get("pages_are_frames")
    if frames is not None and not isinstance(frames, bool):
        raise ValueError(f"params.pages_are_frames must be true or left out, got {frames!r}")
    if mark is not None and mark not in MARKS:
        raise ValueError(f"params.mark must be one of {list(MARKS)} or left out ('point'), got {mark!r}")
    if untracked is not None and untracked not in UNTRACKED:
        raise ValueError(f"params.untracked must be one of {list(UNTRACKED)} or left out (a spot in no track is "
                         f"refused), got {untracked!r}")
    if unit is not None and not (isinstance(unit, str) and (unit.lower() in PIXEL or unit in NM)):
        raise ValueError(f"params.unit must be 'pixel' or one of {sorted(NM)}, the unit the table's positions are "
                         f"in, or left out (the table's units line says it), got {unit!r}")
    if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float))
                             or not math.isfinite(size) or size <= 0):
        raise ValueError("params.pixel_size must be a positive number, the length of one pixel in the unit of the "
                         f"table's positions, got {size!r}")
    if size is not None and unit is not None:
        raise ValueError("params.unit and params.pixel_size both say how positions become pixels (unit: through "
                         "the movie's own pixel size; pixel_size: by that number); set one")
    tables = [u for u in src.urls if _file_name(u).lower().endswith(".csv")]
    movies = [u for u in src.urls if _file_name(u).lower().endswith((".tif", ".tiff"))]
    if len(movies) != 1 or len(tables) > 1 or len(tables) + len(movies) != len(src.urls):
        raise ValueError("urls must be one movie (.tif or .tiff: the raw, or a label movie) or one TrackMate spots "
                         f"table (.csv) and its movie (a label of spots), got {len(movies)} movie(s), {len(tables)} "
                         f"table(s) and {len(src.urls) - len(movies) - len(tables)} other(s): {list(src.urls)}")
    label_only = [k for k in ("mark", "pixel_size", "unit", "untracked") if params.get(k) is not None]
    if not tables and label_only:
        raise ValueError(f"params {label_only} are for the label of spots (urls: a spots table and the movie); the "
                         "urls name a movie alone")
    if tables:
        # a table is of the movie whose name it starts with: '<stem>-spots.csv' of '<stem>.tif'. Checked before
        # anything is read: every movie of a dataset has the same frames, so the table of another movie would
        # fit it and mark cells that are not there
        stem, table = _stem(_file_name(movies[0])), _file_name(tables[0])
        if not table.startswith(stem) or table[len(stem):len(stem) + 1].isalnum():
            raise ValueError(f"the table {table!r} is not of the movie {_file_name(movies[0])!r}: a TrackMate spots "
                             f"table is named after its movie, {stem + '-spots.csv'!r} here, and that is the one to "
                             "bind, in whatever folder it lies (a folder may hold the table of another movie beside "
                             f"a movie). The urls are {list(src.urls)}")
    movie = _open_movie(movies[0], io, bool(frames))
    return _spots(tables[0], movie, io, params) if tables else movie
