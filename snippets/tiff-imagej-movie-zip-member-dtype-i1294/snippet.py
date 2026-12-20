"""One ImageJ TIFF movie (a file that holds every frame, written by ImageJ or by tifffile with an ImageJ header),
from a zip member or a plain URL, as one array with a time axis: `frames=30` is tyx, with `channels=2` tcyx, with
`slices` a z as well. The header of the first page says how many pages there are and what they are, and ImageJ's
page order (channels within slices within frames) says which page is which, so frame i is the i-th run of pages in
the file.

A deflated zip member is inflated where it lies in the zip, forwards and only as far as the frame a read asks
for; it is never staged whole. With `dtype` (uint8, uint16 or uint32) a file that holds whole, non-negative
numbers in another type (float32 label ids) is returned in that type, each value checked, none changed.

Of an uncompressed page only the rows a read asks for are taken, of a page compressed in strips only the strips
that hold them, and no page of a frame that was not asked for is decoded."""
from __future__ import annotations

import io as stdio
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

NAME = "tiff-imagej-movie-zip-member-dtype-i1294"
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
JPEG = (6, 7, 34892)     # compressions whose strips are not decoded from their own bytes alone (the page's tables)
READ = 1 << 16      # packed bytes given to the inflater at a time
BLOCK = 1 << 20     # inflated bytes taken from it at a time
STEP = 1 << 23      # inflated bytes between two kept inflater states ...
MARKS = 256         # ... or more, so that a member of any length keeps at most this many (about 40 KiB each)
GRID = 1 << 20      # `io` fetches and keeps a file in blocks of this size: a read of packed bytes ends on one
PIECE = 8 * GRID    # one range request of `io`
AHEAD = 4 * PIECE   # the most packed bytes asked for in one read: four requests side by side
SPARE = 1 << 17     # packed bytes asked for beyond the estimate of what a read needs (and 1/16 of the estimate)
SLACK = 1024        # bytes allowed for the extra field of a member's local header, which the directory does not give
SHOWN = 40          # names quoted in an error that lists what a zip holds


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
    (`aim`, when the caller knows it will go further), by the member's own ratio and a little more, and where a
    stream is read on and on, an eighth of what is behind the cursor: `io` turns a long read into range requests
    of 8 MiB, four at a time, where reads of the inflater's own size would each be a request of 1 MiB."""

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


def _tiffs(io: IO, zip_url: str) -> str:
    """The TIFF members of a zip, for an error."""
    names = sorted(n for n in io.list(zip_url) if n.lower().endswith((".tif", ".tiff")))
    if not names:
        return "it holds no .tif or .tiff member"
    more = f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else ""
    return f"its {len(names)} TIFF members are: {', '.join(repr(n) for n in names[:SHOWN])}{more}"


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
    """(the TIFF's bytes as a seekable file, what a read of it costs). A plain file and a stored member are read
    by range; a deflated member is inflated in place, through range reads of the zip; only a file whose server
    gives no ranges is staged whole."""
    zip_url, member = _split(url)
    try:
        return io.open(url), "plane"
    except KeyError:
        if member is None:
            raise
        raise ValueError(f"{zip_url} has no member {member!r}; {_tiffs(io, zip_url)}") from None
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


def _rows_of(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those rows."""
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
    def __init__(self, fh: BinaryIO, access: str, url: str, axes: object, channel: int | None, dtype: object):
        self._fh, self.access, self._url = fh, access, url
        self._lock = threading.Lock()       # the file has one place, and a deflated member one cursor
        fh.seek(0)                          # tifffile takes the stream's place for the start of the file
        try:
            self.tif = tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e})") from None
        first = tif.pages.first
        page = f"pages of {tuple(first.shape)} (tifffile {first.axes!r}), {first.dtype}"
        if not tif.is_imagej:
            kind = "an OME-TIFF" if tif.is_ome else "a TIFF without an ImageJ header"
            raise ValueError(f"{url} is {kind} ({page}; its first page's description starts "
                             f"{first.description[:60]!r}). {NAME} reads ImageJ TIFFs, whose header "
                             "(ImageJ=... images= frames= slices= channels=) says which page is which frame")
        meta = tif.imagej_metadata or {}
        images = _count(meta, "images")
        sizes = {"t": _count(meta, "frames"), "z": _count(meta, "slices"), "c": _count(meta, "channels")}
        said = (f"ImageJ header images={images} frames={sizes['t']} slices={sizes['z']} channels={sizes['c']}, "
                f"{page}")
        if first.dtype is None or len(first.shape) != 2 or first.samplesperpixel != 1:
            raise ValueError(f"{url}: {said}: {first.samplesperpixel} samples a pixel; {NAME} reads single-sample "
                             "(grey) pages, a channel being a page")
        if sizes["t"] * sizes["z"] * sizes["c"] == 1 and images > 1:
            sizes["z"] = images             # a stack whose header names no axis: slices, as ImageJ opens it
        if sizes["t"] * sizes["z"] * sizes["c"] != images:
            raise ValueError(f"{url}: {said}: frames x slices x channels is not the number of images, so the header "
                             "does not say which page is which")
        # ImageJ's page order: channels within slices within frames, so page = (t * slices + z) * channels + c
        lead = [(a, n) for a, n in sizes.items() if n > 1]
        self._ny, self._nx = (int(n) for n in first.shape)
        file_axes, file_shape = "".join(a for a, _ in lead) + "yx", tuple(n for _, n in lead) + (self._ny, self._nx)
        self._native = np.dtype(first.dtype).newbyteorder("=")
        self._disk = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        has = f"{said}: axes {file_axes!r} {file_shape}, {self._native.name}"
        if axes is not None:
            if (not isinstance(axes, str) or not set(axes) <= set("tczyx") or len(set(axes)) != len(axes)
                    or len(axes) != len(file_axes) or axes[-2:] != "yx"):
                raise ValueError(f"{url}: params.axes {axes!r} must be one letter of 'tczyx' for each of the "
                                 f"{len(file_axes)} axes {file_shape} of the file, ending in 'yx'; the file has "
                                 f"{has}")
            lead = [(a, n) for a, (_, n) in zip(axes, lead)]
        self._lead = tuple(n for _, n in lead)
        self._letters = "".join(a for a, _ in lead)
        self._fixed: dict[str, int] = {}    # the axes the array does not present, and the index read on each
        if channel is not None:
            if "c" not in self._letters:
                raise ValueError(f"{url}: params.channel is set, but the file has no channel axis ({has}); leave "
                                 "channel out")
            n = self._lead[self._letters.index("c")]
            if not 0 <= channel < n:
                labels = meta.get("Labels")
                names = f" (slice labels of the first pages: {[str(s)[:60] for s in labels[:n]]})" if labels else ""
                raise ValueError(f"{url}: params.channel {channel} is not a channel of the file, which has {has}: "
                                 f"channel is 0..{n - 1}{names}")
            self._fixed["c"] = channel
        self.axes = "".join(a for a in self._letters if a not in self._fixed) + "yx"
        self.shape = tuple(n for a, n in lead if a not in self._fixed) + (self._ny, self._nx)
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"{url}: params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; the file has "
                             f"{has}. Leave params.dtype out to get the values as stored")
        if dtype is not None and self._native.kind not in "buif":
            raise ValueError(f"{url}: params.dtype {dtype} is set, but the file has {has}, which are not real "
                             "numbers; leave params.dtype out to get the values as stored")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else self._native
        self._images = images
        self._row = self._nx * self._disk.itemsize          # bytes of one row of a page
        self._nbytes = self._ny * self._row
        # one run: every page's pixels follow the first page's, the other IFDs (if any) behind them, as ImageJ
        # writes a stack and tifffile an uncompressed one. Then no IFD but the first is needed. Any other file
        # (compressed pages, an IFD before each page) is read page by page along its chain of IFDs.
        self._start = _run(first, self._nbytes)
        if self._start is not None and images > 1:
            follows, end = _next_ifd(fh, tif, first.offset), self._start + images * self._nbytes
            if end > tif.filehandle.size:
                raise ValueError(f"{url}: {has}, but the file's {tif.filehandle.size} bytes do not hold "
                                 f"{images} pages of {self._nbytes} bytes from byte {self._start}")
            if 0 < follows < end:
                self._start = None
        self._pages: dict[int, tifffile.TiffPage] = {0: first}
        self.voxel_size_nm = _voxel_size(tif, meta, self.axes)

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()
        if hasattr(self, "_fh"):
            self._fh.close()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        idx = tuple(self._fixed[a] if a in self._fixed else region.get(a, slice(None)) for a in self._letters)
        keys = np.arange(self._images).reshape(self._lead)[idx]       # the pages asked for, in the array's order
        rows, cols = region.get("y", slice(None)), region.get("x", slice(None))
        lo, hi, first = _rows_of(rows, self._ny)
        if not np.size(keys) or hi <= lo:   # nothing is asked for: the shape the selection has, nothing read
            return np.empty(np.shape(keys) + np.empty((self._ny, self._nx), bool)[rows, cols].shape, self.dtype)
        last = int(np.max(keys))
        with self._lock:
            planes = [self._same(self._rows(int(k), lo, hi, last), int(k))[first][..., cols] for k in np.ravel(keys)]
        out = np.stack(planes).reshape(np.shape(keys) + planes[0].shape)
        return np.array(out, dtype=self.dtype)      # a copy, in the native byte order

    def _page(self, k: int) -> tifffile.TiffPage:
        """Page k of the file, from its own IFD; the chain of IFDs is followed as far as k and no further."""
        page = self._pages.get(k)
        if page is None:
            try:
                page = self.tif.pages[k]
            except IndexError:
                raise ValueError(f"{self._url}: the ImageJ header says images={self._images}, but the file has no "
                                 f"page {k}: its chain of IFDs ends before it") from None
            first = self._pages[0]
            if not isinstance(page, tifffile.TiffPage) or (page.shape, page.dtype, page.samplesperpixel) != (
                    first.shape, first.dtype, first.samplesperpixel):
                raise ValueError(f"{self._url}: page {k} is {getattr(page, 'shape', None)} "
                                 f"{getattr(page, 'dtype', None)}, the first page {first.shape} {first.dtype}; the "
                                 "pages of a movie are alike")
            self._pages[k] = page
        return page

    def _bytes(self, k: int, start: int, lo: int, hi: int) -> np.ndarray:
        n = (hi - lo) * self._row
        self._fh.seek(start + lo * self._row)
        data = self._fh.read(n)
        if len(data) != n:
            raise OSError(f"{self._url}: page {k} ends after {len(data)} of the {n} bytes of rows {lo}..{hi - 1}")
        return np.frombuffer(data, self._disk).reshape(hi - lo, self._nx)

    def _rows(self, k: int, lo: int, hi: int, last: int) -> np.ndarray:
        """Rows lo..hi-1 of page k, whole in width, as stored; this read goes on as far as page `last`."""
        fh = self._fh
        if self._start is not None:             # one run: the page's place follows from the first page's
            if isinstance(fh, _Inflated):
                fh.aim = self._start + last * self._nbytes + hi * self._row
            block = self._bytes(k, self._start + k * self._nbytes, lo, hi)
            if isinstance(fh, _Inflated) and k == self._images - 1 and hi == self._ny:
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
                raise OSError(f"{self._url}: page {k} strip {i}: {len(data)} of {page.databytecounts[i]} bytes read")
            segment, _, shape = page.decode(data, i)
            rows = min(rps, self._ny - i * rps)
            if segment is None or shape[1] != rows:
                raise ValueError(f"{self._url}: page {k} strip {i} decodes to {shape[1]} rows, not its {rows}")
            parts.append(np.asarray(segment).reshape(rows, self._nx))
        return np.concatenate(parts)[lo - lo // rps * rps:hi - lo // rps * rps]

    def _same(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, values of page k as stored, in the array's dtype. With params.dtype, raises ValueError unless
        every value is the same number after the conversion: whole, not negative, finite and within the type."""
        if not self._convert:
            return a
        with np.errstate(invalid="ignore", over="ignore"):      # a NaN or a number outside the type: caught below
            out = a.astype(self.dtype)
        if np.array_equal(out, a):
            return out
        a = a.astype(a.dtype.newbyteorder("="))
        finite = a[np.isfinite(a)]
        whole = finite.size == a.size and bool(np.all(finite == np.trunc(finite)))
        lo, hi = (finite.min().item(), finite.max().item()) if finite.size else (0, 0)   # Python numbers: exact
        has = f"{a.dtype.name} values from {lo} to {hi}" if finite.size else f"{a.dtype.name} values"
        if finite.size != a.size:
            has += f", {a.size - finite.size} of {a.size} NaN or infinite"
        elif not whole:
            has += f", {int(np.count_nonzero(finite != np.trunc(finite)))} of {a.size} not whole numbers"
        fits = [d for d in DTYPES if whole and finite.size and lo >= 0 and hi <= np.iinfo(d).max]
        advice = (f"the smallest of {', '.join(DTYPES)} that holds them is {fits[0]}" if fits else
                  f"none of {', '.join(DTYPES)} holds them; leave params.dtype out to get them as stored")
        raise ValueError(f"{self._url}: page {k} has {has} in the rows read, which params.dtype "
                         f"{self.dtype.name} would change; {advice}")


def _voxel_size(tif: tifffile.TiffFile, meta: dict, axes: str) -> dict[str, float] | None:
    """From ImageJ's unit with X/YResolution (pixels per unit) and spacing; None when the file states no unit."""
    if meta.get("unit") not in NM:
        return None
    out: dict[str, float] = {}
    scale, tags = NM[meta["unit"]], tif.pages.first.tags
    for a, tag in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[tag].value if tag in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    spacing = meta.get("spacing")
    if "z" in axes and isinstance(spacing, (int, float)) and spacing > 0:      # NaN is not
        out["z"] = float(spacing) * scale
    return out or None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file that holds every frame, got {len(src.urls)} urls")
    url = src.urls[0]
    channel = src.params.get("channel")
    if channel is not None and (isinstance(channel, bool) or not isinstance(channel, int)):
        raise ValueError(f"{url}: params.channel must be an integer (0-based), got {channel!r}")
    params = (src.params.get("axes"), channel, src.params.get("dtype"))
    fh, access = _open(url, io)
    try:
        try:
            return _Movie(fh, access, url, *params)
        except NeedsFetch:      # a server that ignores Range says so at the first read: the file is staged whole
            fh.close()
            fh = open(io.fetch(url), "rb")
            return _Movie(fh, "file", url, *params)
    except BaseException:
        fh.close()
        raise
