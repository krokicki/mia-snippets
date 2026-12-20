"""One single-channel TIFF movie or stack, at a plain URL or as a member of a zip (`<zip url>::<member>`), whole:
a time series is one array with a `t` axis (tyx, tzyx), in the file's own dtype, the frames in the order of the
pages in the file.

The pages are found without reading the file through, in the first of three ways that fits:

- an ImageJ stack is read as ImageJ reads it, from the first IFD and its description: `images` uncompressed
  pages follow each other from the first strip (so a stack over 4 GB, which has one IFD, is read like any other);
- a plain multi-page TIFF whose IFDs keep a fixed step (page, IFD, page, IFD, ... as MATLAB and many cameras
  write), shown by its first two IFDs and its length, has the IFD of page k at first IFD + k steps. A read takes
  the page's rows from where that IFD says they are, and checks that it is the IFD of a page like the first and
  names the next one a step on, so a file that leaves the rhythm raises, never returns other bytes;
- any other file is listed by tifffile (`series[0]`), which reads every IFD.

A deflated zip member is read in place through a seekable inflater over range reads of the zip: the stream is
inflated forwards, a copy of the inflater's state is kept every few MiB, and a later read starts from the copy
before its bytes. Neither the zip nor the member is staged, and a read of frame k fetches the member's packed
bytes up to that frame, once. Of an uncompressed page only the rows a read asks for are taken from the file."""
from __future__ import annotations

import io as stdio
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

NAME = "tiff-movie-zip-member-i1275"
MIB = 1 << 20
READ = 1 << 16      # packed bytes of a deflated member given to the inflater at a time
BLOCK = MIB         # inflated bytes taken from it at a time
STEP = 4 * MIB      # inflated bytes between two kept inflater states ...
MARKS = 512         # ... or more, so that a member of any length keeps at most this many (about 100 KiB each)
AHEAD = 8 * MIB     # packed bytes asked of the zip in one request, once past the member's head
SHOWN = 40          # names quoted in an error that lists what a zip holds
ORDER = "tczyx"
DTYPES = ("uint8", "uint16", "uint32")      # what params.dtype may name, smallest first
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


class _Packed:
    """The packed bytes of a zip member, bytes [offset, offset + length) of the zip. The zip is asked for them a
    piece at a time: the member's head first (up to the second 1 MiB boundary of the zip after its start, which
    holds a TIFF's header), then the 8 MiB of the zip that hold the byte wanted, on 8 MiB boundaries, so that a
    pass over the member is one request per 8 MiB and a second pass asks for the same pieces, which `io` holds."""

    def __init__(self, base: BinaryIO, offset: int, length: int):
        self._base, self._offset, self.length = base, offset, length
        self._head = min(length, (offset // MIB + 2) * MIB - offset)
        self._at, self._piece = 0, b""

    def read(self, pos: int, n: int) -> bytes:
        """Up to n bytes from `pos` of the member (fewer at the end of a piece, none at the member's end)."""
        if not self._at <= pos < self._at + len(self._piece):
            if pos >= self.length:
                return b""
            if pos < self._head:
                lo, hi = 0, self._head
            else:
                k = (self._offset + pos) // AHEAD
                lo, hi = max(self._head, k * AHEAD - self._offset), min(self.length, (k + 1) * AHEAD - self._offset)
            self._base.seek(self._offset + lo)
            parts, left = [], hi - lo
            while left:                         # a raw file may return fewer bytes than asked for
                part = self._base.read(left)
                if not part:
                    break
                parts.append(part)
                left -= len(part)
            self._at, self._piece = lo, b"".join(parts)
        return self._piece[pos - self._at:pos - self._at + n]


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
    the zip's directory entry."""

    def __init__(self, packed: _Packed, size: int, crc: int, name: str):
        self._packed, self._size, self._want, self._name = packed, size, crc, name
        self._step = max(STEP, -(-size // MARKS))
        self._marks: list[tuple[int, int, object]] = [(0, 0, zlib.decompressobj(-15))]   # (out, fed, inflater)
        self._at = [0]                      # the marks' inflated offsets, for bisect
        self._cursor = _Cursor(self._marks[0][2].copy(), 0, 0)
        self._crc, self._summed, self._pos = 0, 0, 0     # the CRC of the first `_summed` inflated bytes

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

    def _advance(self, c: _Cursor) -> None:
        """One more block from the cursor's inflater."""
        d = c.inflater
        if d.eof:
            raise OSError(f"{self._name} inflates to {c.out} bytes, its directory entry says {self._size}")
        data = d.unconsumed_tail
        if not data:
            data = self._packed.read(c.fed, READ)
            if not data:
                raise OSError(f"{self._name}: its deflate stream ends after {c.out} inflated bytes, its directory "
                              f"entry says {self._size}")
            c.fed += len(data)
        try:
            c.block = d.decompress(data, BLOCK)
        except zlib.error as e:
            raise OSError(f"{self._name}: not a deflate stream at inflated byte {c.out} ({e})") from None
        start, c.out = c.out, c.out + len(c.block)
        if c.out > self._size:
            raise OSError(f"{self._name} inflates to more than the {self._size} bytes its directory entry says")
        if start <= self._summed < c.out:           # the first pass over these bytes
            self._crc = zlib.crc32(c.block[self._summed - start:], self._crc)
            self._summed = c.out
            if self._summed == self._size and self._crc != self._want:
                raise OSError(f"{self._name} inflates to CRC {self._crc:08x}, its directory entry says "
                              f"{self._want:08x}")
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
                self._advance(c)
                continue
            first = self._pos - (c.out - len(c.block))
            piece = c.block[first:first + end - self._pos]
            parts.append(piece)
            self._pos += len(piece)
        return b"".join(parts)

    def readall(self) -> bytes:
        return self.read(-1)

    def readinto(self, b) -> int:
        view = memoryview(b).cast("B")      # tifffile reads into arrays of wider items
        data = self.read(len(view))
        view[:len(data)] = data
        return len(data)


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as `io` splits: "::" in the path, not in an IPv6 host."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _quote(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names) - SHOWN} more)" if len(names) > SHOWN else "")


def _stream(url: str, io: IO) -> tuple[BinaryIO, str, int]:
    """(the TIFF's bytes as a seekable file, how they are read, their length). How: `range` (range reads of a
    plain file or a stored member), `inflate` (a deflated member, inflated in place), `staged` (a file `io`
    holds whole: the cache has it, or its server takes no Range)."""
    zip_url, member = _split(url)
    try:
        try:
            fh, how = io.open(url), "range"
        except NeedsFetch:
            if member is None:
                fh, how = open(io.fetch(url), "rb"), "staged"
            else:
                try:
                    base = io.open(zip_url)
                except NeedsFetch:              # a zip on a server without Range: the member, whole
                    fh, how = open(io.fetch(url), "rb"), "staged"
                else:
                    return _inflated(base, zip_url, member)
    except KeyError:
        if member is None:
            raise
        names = [n for n in io.list(zip_url) if not n.endswith("/")]
        tiffs = [n for n in names if n.lower().endswith((".tif", ".tiff"))]
        raise ValueError(f"{zip_url} has no member {member!r}; its TIFF files are: {_quote([repr(n) for n in tiffs])}"
                         f" ({len(names) - len(tiffs)} other files)") from None
    if isinstance(fh, stdio.RawIOBase):         # range reads: a small buffer serves tifffile's many short reads
        fh = stdio.BufferedReader(fh, 1 << 16)
    else:
        how = "staged"
    size = fh.seek(0, 2)
    fh.seek(0)                                  # tifffile reads a file from where it stands
    return fh, how, size


def _inflated(base: BinaryIO, zip_url: str, member: str) -> tuple[BinaryIO, str, int]:
    """A deflated member of the zip `base` as a seekable file, read through the zip's own directory."""
    if isinstance(base, stdio.RawIOBase):       # range reads: one buffer of a block serves zipfile's small reads
        base = stdio.BufferedReader(base, MIB)
    with zipfile.ZipFile(base) as z:            # closing it leaves a file that was passed in open
        info = z.getinfo(member)                # `io` has found the member: the name is in the directory
    if info.flag_bits & 1:
        raise ValueError(f"{zip_url}::{member} is encrypted")
    base.seek(info.header_offset)
    head = base.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise ValueError(f"{zip_url}::{member}: no local file header at byte {info.header_offset} of the zip")
    name_len, extra_len = struct.unpack("<2H", head[26:30])
    packed = _Packed(base, info.header_offset + 30 + name_len + extra_len, info.compress_size)
    return _Inflated(packed, info.file_size, info.CRC, f"{zip_url}::{member}"), "inflate", info.file_size


def _next_ifd(tif: tifffile.TiffFile, offset: int) -> int:
    """The offset of the IFD that follows the one at `offset` (0: none), from its own last word."""
    fh, order = tif.filehandle, "<" if tif.byteorder == "<" else ">"
    count, entry, word = ("Q", 20, "Q") if tif.is_bigtiff else ("H", 12, "I")   # entry count, entry bytes, offset
    fh.seek(offset)
    n = struct.unpack(order + count, fh.read(struct.calcsize(count)))[0]
    fh.seek(offset + struct.calcsize(count) + entry * n)
    return struct.unpack(order + word, fh.read(struct.calcsize(word)))[0]


def _page_at(tif: tifffile.TiffFile, offset: int, index: int) -> tifffile.TiffPage | None:
    """The page whose IFD is at `offset`, or None when tifffile reads no IFD there."""
    try:
        tif.filehandle.seek(offset)
        return tifffile.TiffPage(tif, index=index)
    except Exception:
        return None


def _kind(page: tifffile.TiffPage | tifffile.TiffFrame) -> tuple:
    """What two pages must share to be pages of one array."""
    return tuple(page.shape), str(page.dtype), int(page.compression)


def _run(page: tifffile.TiffPage | tifffile.TiffFrame) -> int | None:
    """Where a page's first row starts when its rows lie in the file as they are returned, one after the other
    from there (uncompressed strips of whole rows, each where the one before ends its rows), else None. The last
    strip may be padded to a full strip, as MATLAB writes it."""
    key = page.keyframe
    if (key.compression != 1 or key.is_tiled or key.dtype is None or key.dtype.kind not in "uif"
            or key.dtype.itemsize * 8 != key.bitspersample or key.fillorder != 1 or key.predictor != 1
            or len(key.shape) != 2 or key.samplesperpixel != 1 or key.imagedepth != 1):
        return None
    ny, nx = key.shape
    row, rps = nx * key.dtype.itemsize, min(int(key.rowsperstrip), ny)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != -(-ny // rps) or len(counts) != len(offsets) or not offsets[0]:
        return None
    for i in range(len(offsets)):
        if offsets[i] != offsets[0] + i * rps * row or counts[i] < min(rps, ny - i * rps) * row:
            return None
    return int(offsets[0])


class _Pages:
    """Where the pages of one file are. `dims` are the axes that count pages, in the file's order with the last
    fastest, as [letter of tcz or None when the file does not name it, length]; lengths of 1 are left out.
    Pages in a row: `start` and `step` place page k's first row at start + k * step. Pages in a fixed rhythm
    with their IFDs: `ifd` and `step` place page k's IFD at ifd + k * step, and the IFD says where its rows are.
    Otherwise page k is tifffile's `series[0].pages[k]`."""

    def __init__(self, dims: list[list], said: str, start: int | None = None, step: int = 0, ifd: int | None = None,
                 series: tifffile.TiffPageSeries | None = None):
        self.dims, self.said, self.start, self.step, self.ifd, self.series = dims, said, start, step, ifd, series
        self.n = int(np.prod([n for _, n in dims], dtype=np.int64))


def _scan(tif: tifffile.TiffFile, size: int, where: str) -> _Pages:
    """What the file holds, from its headers: no pixel is decoded."""
    first = tif.pages.first
    if first.dtype is None or len(first.shape) != 2:
        raise ValueError(f"{where}: its pages are {first.shape} (axes {first.axes!r}, {first.samplesperpixel} "
                         f"samples a pixel, {first.bitspersample} bits); {NAME} reads single-channel pages (grey "
                         "or palette-indexed), not RGB or other multi-sample pages")
    nbytes, start = int(np.prod(first.shape)) * first.dtype.itemsize, _run(first)
    if tif.is_imagej:
        # ImageJ reads its own stacks from the first IFD and the description: `images` pages follow each other
        # from the first strip, channels fastest, then slices, then frames. The other IFDs, where there are any,
        # come after the pixels; a stack over 4 GB has none.
        meta = tif.imagej_metadata or {}
        counts = {a: int(meta.get(k, 1)) for a, k in (("t", "frames"), ("z", "slices"), ("c", "channels"))}
        images = int(meta.get("images", 1))
        if not any(k in meta for k in ("frames", "slices", "channels")):
            counts["z"] = images                # a stack without a hyperstack line: its images are slices
        said = "ImageJ " + " ".join(f"{k}={meta[k]}" for k in ("images", "frames", "slices", "channels") if k in meta)
        if start is not None and min(counts.values()) >= 1 and int(np.prod(list(counts.values()))) == images \
                and start + images * nbytes <= size:
            follows = _next_ifd(tif, first.offset)
            if follows == 0 or follows >= start + images * nbytes:
                return _Pages([[a, n] for a, n in counts.items() if n > 1], said, start, nbytes)
    elif not (tif.is_ome or tif.is_shaped) and start is not None:
        # A plain multi-page TIFF. Its IFDs are spread through the file, and following them reads it through (all
        # of a deflated member). Where the second IFD is of a page like the first and the file ends a whole
        # number of steps (second IFD - first IFD) after the first page's own end, the IFDs are taken to keep that
        # step, and each read checks the IFD of the page it takes (`_Movie._where`). A page's end is the end of
        # its IFD's values when its rows come first (the next page's rows start there), else the end of its rows;
        # a file may be one pad byte longer.
        ifd, follows = first.offset, _next_ifd(tif, first.offset)
        if follows > ifd:
            step, second = follows - ifd, _page_at(tif, follows, 1)
            if second is not None and _kind(second) == _kind(first) and (begins := _run(second)) is not None:
                end = begins if start < ifd < begins else start + sum(first.databytecounts) if ifd < start else 0
                if end and size >= end and (size - end) % step in (0, 1):
                    n = (size - end) // step + 1
                    return _Pages([[None, n]], f"a plain TIFF of {n} pages", None, step, ifd)
    s = tif.series[0]                           # every other layout: tifffile's series (it reads the IFDs)
    said = f"tifffile axes {s.axes!r} shape {tuple(s.shape)}"
    if tuple(s.shape[-2:]) != tuple(first.shape) or any(a in "S" for a in s.axes[:-2]):
        raise ValueError(f"{where}: {said}, pages {tuple(first.shape)}; {NAME} reads files whose pages are the yx "
                         "planes of the array")
    dims = [[{"T": "t", "Z": "z", "C": "c"}.get(a), int(n)] for a, n in zip(s.axes[:-2], s.shape[:-2]) if n > 1]
    pages = _Pages(dims, said, series=s)
    if len(s.pages) == 1 and pages.n > 1:       # one IFD for every page (a series tifffile calls truncated)
        if start is None or start + pages.n * nbytes > size:
            raise ValueError(f"{where}: {said} in one IFD whose data is not {pages.n} uncompressed pages in a row "
                             f"({size:,} B in the file)")
        pages.start, pages.step = start, nbytes
    elif len(s.pages) != pages.n or any(p is None for p in s.pages):
        raise ValueError(f"{where}: {said}, {pages.n} planes, but {len(s.pages)} pages in this file (pages kept in "
                         f"other files, or several planes a page); {NAME} reads a page per plane")
    return pages


def _voxel(tif: tifffile.TiffFile, axes: str) -> dict[str, float] | None:
    """nm per pixel as the file states it: OME PhysicalSize*, or ImageJ's unit with X/YResolution and spacing. A
    plain TIFF's resolution tags are a print size, not a pixel size. z only for an array that has z."""
    out: dict[str, float] = {}
    first = tif.pages.first
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale = NM[tif.imagej_metadata["unit"]]
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = first.tags[tag].value if tag in first.tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        spacing = tif.imagej_metadata.get("spacing")
        if isinstance(spacing, (int, float)) and spacing > 0:
            out["z"] = float(spacing) * scale
    return {a: v for a, v in out.items() if a in axes} or None


class _Movie:
    def __init__(self, tif: tifffile.TiffFile, pages: _Pages, how: str, url: str, io: IO, params: dict):
        self._tif, self._pages, self._url = tif, pages, url
        first = tif.pages.first
        ny, nx = (int(v) for v in first.shape)
        self._stored = np.dtype(first.dtype).newbyteorder("<" if tif.byteorder == "<" else ">")
        native = np.dtype(first.dtype).newbyteorder("=")
        sizes = [n for _, n in pages.dims]
        has = (f"{pages.said}: " + (" x ".join(str(n) for n in sizes) + " pages" if sizes else "one page")
               + f" of {ny} x {nx} {native.name}")
        names, axes = [a for a, _ in pages.dims], params.get("axes")
        letters = len(sizes) + 2
        if axes is not None:
            if (not isinstance(axes, str) or len(axes) != letters or axes[-2:] != "yx"
                    or len(set(axes)) != letters or not set(axes[:-2]) <= set("tzc")):
                raise ValueError(f"{url}: params.axes {axes!r} does not fit the file, which has {has}: it is "
                                 f"{letters} letters, one of t, z or c for each of the {len(sizes)} page axes "
                                 f"{tuple(sizes)} in the file's order (the last fastest), then yx"
                                 + (f"; the file itself says {''.join(names)}yx" if sizes and all(names) else ""))
            names = list(axes[:-2])
        elif not all(names):
            raise ValueError(f"{url}: {has}, and the file does not say what its pages are; set params.axes: 'tyx' "
                             "when the pages are the frames of a movie in the order they were taken, 'zyx' when "
                             "they are the planes of a stack (with a reason in the binding)"
                             if len(sizes) == 1 else
                             f"{url}: {has}, and the file does not name these axes; set params.axes, one of t, z "
                             f"or c for each of the {len(sizes)} page axes {tuple(sizes)} in the file's order, "
                             "then yx (with a reason in the binding)")
        elif len(set(names)) != len(names):
            raise ValueError(f"{url}: {has} names an axis twice; set params.axes, one of t, z or c for each of "
                             f"the {len(sizes)} page axes {tuple(sizes)} in the file's order, then yx")
        order = sorted(range(len(names)), key=lambda i: ORDER.index(names[i]))      # the array is t, c, z, y, x
        self._grid = np.arange(pages.n, dtype=np.int64).reshape(sizes).transpose(order)   # the page of each plane
        self.axes = "".join(names[i] for i in order) + "yx"
        self.shape = tuple(int(n) for n in self._grid.shape) + (ny, nx)
        dtype = params.get("dtype")
        if dtype is not None and (not isinstance(dtype, str) or dtype not in DTYPES):
            raise ValueError(f"{url}: params.dtype {dtype!r} is not one of {', '.join(DTYPES)}; the file has "
                             f"{has}. Leave params.dtype out to get the values as stored")
        self._convert = dtype is not None
        self.dtype = np.dtype(dtype) if self._convert else native
        self.voxel_size_nm = None if params.get("ignore_voxel_size") else _voxel(tif, self.axes)
        runs = pages.start is not None or _run(first) is not None      # a file in a rhythm has pages that are runs
        self.access = "file" if how != "range" else "chunk" if runs else "plane"
        # range reads of a plain file go to `io` together, so the rows of several planes are few requests
        self._many = getattr(io, "read_many", None) if how == "range" and _split(url)[1] is None else None
        self._lock = threading.Lock()       # the file has one place, and a deflated member one cursor
        self._found: dict[int, int] = {}    # of a file read by its rhythm: page -> where its rows start
        self._last: tuple[int, np.ndarray] | None = None        # the last page decoded whole
        if pages.ifd is not None and how != "inflate":
            self._where(pages.n - 1)        # the last page ends the file: its IFD is one short read

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        if hasattr(self, "_tif"):
            self._tif.close()

    def _where(self, k: int) -> int:
        """Where the rows of page k start, in a file read by the rhythm of its IFDs: from the IFD at first IFD +
        k steps, which must be that of a page like the first, stored as a run of rows, and name the next IFD one
        step on (none after the last page)."""
        p = self._pages
        if k not in self._found:
            at = p.ifd + k * p.step
            page = _page_at(self._tif, at, k)
            begins = None if page is None or _kind(page) != _kind(self._tif.pages.first) else _run(page)
            try:
                follows = _next_ifd(self._tif, at)
            except struct.error:            # the file ends before it
                follows = -1
            if begins is None or follows != (0 if k == p.n - 1 else at + p.step):
                raise ValueError(f"{self._url}: page {k} of {p.n} is not where the file's first two pages put it "
                                 f"(an IFD at byte {at}, {p.step} bytes from one IFD to the next): the file does "
                                 f"not keep one step from page to page, which {NAME} takes from its first two IFDs "
                                 "and its length")
            self._found[k] = begins
        return self._found[k]

    def _rows(self, ks: list[int], lo: int, hi: int) -> list[np.ndarray]:
        """Rows [lo, hi) of each of the pages `ks`, whole in x, as stored."""
        p, nx = self._pages, self.shape[-1]
        row, fh = nx * self._stored.itemsize, self._tif.filehandle
        if p.start is not None:
            at = [p.start + k * p.step for k in ks]
        elif p.ifd is not None:
            at = [self._where(k) for k in ks]
        else:
            at = [_run(p.series.pages[k]) for k in ks]
        out: list[np.ndarray | None] = [None] * len(ks)
        spans = [(i, a + lo * row, a + hi * row) for i, a in enumerate(at) if a is not None]
        if self._many and spans:
            bodies = self._many([(self._url, a, b) for _, a, b in spans])
        else:
            bodies = []
            for i, a, b in spans:
                fh.seek(a)
                bodies.append(fh.read(b - a))
        for (i, a, b), body in zip(spans, bodies):
            if body is None or len(body) != b - a:
                raise OSError(f"{self._url}: page {ks[i]} ends after {len(body or b'')} of the {b - a} bytes of "
                              f"rows {lo}..{hi - 1}")
            out[i] = np.frombuffer(body, self._stored).reshape(hi - lo, nx)
        for i, k in enumerate(ks):
            if out[i] is None:              # a page that is compressed, tiled or in pieces: decoded whole
                if self._last is None or self._last[0] != k:
                    self._last = (k, np.asarray(p.series.pages[k].asarray()).reshape(self.shape[-2:]))
                out[i] = self._last[1][lo:hi]
        return out

    def _same(self, a: np.ndarray, k: int) -> np.ndarray:
        """`a`, values of page k as stored, in the array's dtype. With params.dtype, raises ValueError unless
        every value is the same number after the conversion: whole, not negative, finite and within the type."""
        if not self._convert:
            return a.astype(self.dtype, copy=False)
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

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        ny, nx = self.shape[-2:]
        keys = self._grid[tuple(region.get(a, slice(None)) for a in self.axes[:-2])]
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        ys = np.arange(ny)[y]
        tail = np.broadcast_to(np.empty((), bool), (ny, nx))[y, x].shape
        if np.size(keys) == 0 or np.size(ys) == 0:      # no page or no row is asked for: nothing is read
            return np.empty(np.shape(keys) + tail, self.dtype)
        lo, hi = int(np.min(ys)), int(np.max(ys)) + 1
        ks = [int(k) for k in np.ravel(keys)]
        with self._lock:
            rows = self._rows(ks, lo, hi)
            planes = [self._same(r, k)[ys - lo][..., x] for r, k in zip(rows, ks)]
        return np.array(planes, dtype=self.dtype).reshape(np.shape(keys) + tail)     # a copy, in native byte order


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, a movie whose frames are its pages; got {len(src.urls)} urls "
                         "(a movie of a file per frame is another reader's)")
    url = src.urls[0]
    fh, how, size = _stream(url, io)
    try:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF file ({e})") from None
        return _Movie(tif, _scan(tif, size, url), how, url, io, src.params)
    except BaseException:
        fh.close()
        raise
