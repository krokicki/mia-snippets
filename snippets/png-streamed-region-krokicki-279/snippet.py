"""One PNG per array, read by region without the decoded image ever being held: for whole-slide PNGs.

A PNG is one zlib stream of scanlines, each filtered against the scanline above it. Neither can be entered in
the middle, so a region costs inflating the stream from its start to the region's last row; nothing makes a
reader keep what it inflates. `read` inflates the IDAT chunks incrementally (`zlib.decompressobj`), a band of
rows at a time, unfilters each band with the unfiltered row above it, and keeps only the rows and columns
asked for. While it goes it leaves marks (the inflater's state and the row above, every few hundred rows), so
a later read starts at the mark above its region and not at the start of the file.

The unfiltering is libpng's: a band's scanlines, cut at the region's last column, are wrapped as they are
(stored, not deflated again) into a small PNG whose first scanline is the row above the band, and
`imagecodecs` decodes it. A scanline's filter reads only the pixel to its left and the row above, so the band
decodes to the pixels the whole file would give.

Greyscale is `yx`, a file with samples (RGB, RGBA, grey + alpha) `cyx` with the samples in file order; 8 and
16 bits. Interlaced files, palette files and 1/2/4-bit files raise at open.
"""
import struct
import zlib
from typing import Any, BinaryIO, NamedTuple
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                             # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel: grey, RGB, grey+alpha, RGBA
PIECE = 1 << 15                         # compressed bytes handed to the inflater at once
BAND = 8 << 20                          # inflated bytes unfiltered at once, at least (and one row at least)
MARKS = 256                             # marks a file gets at most: the rows between two are a band
STATE = 1 << 16                         # bytes a mark holds besides its row: the inflater's window and input
BUDGET = 1 << 30                        # bytes of marks kept, over every array of the job
KEEP = 64 << 20                         # bytes of the largest block kept for the next read

_marked: list["_Image"] = []            # the arrays that hold marks, the least recently read first
_kept: list[tuple["_Image", int, int, int, int, np.ndarray]] = []      # the last block read (one, or none)


class _Mark(NamedTuple):
    """Where a row starts in the file's zlib stream, and what decoding on from there takes."""
    row: int
    inflater: Any               # a zlib decompressobj that has given every byte above the row; copied, never used
    offset: int                 # file offset of the next compressed byte, or of the next chunk when left is 0
    left: int                   # bytes of the IDAT chunk still to come from there
    crc: int                    # CRC of that chunk as far as the offset
    above: bytes | None         # the row above as the file stores it unfiltered; None for row 0


class _Stream:
    """The inflated scanlines from a mark on: the data of the IDAT chunks, whose CRCs are checked on the way."""

    def __init__(self, fh: BinaryIO, mark: _Mark, url: str):
        self._fh, self._url = fh, url
        self._z = mark.inflater.copy()
        self._offset, self._left, self._crc = mark.offset, mark.left, mark.crc     # where the file is read next
        self._tail = b""                    # compressed bytes read and not inflated yet: the end of `_last`
        self._last, self._before = b"", 0   # the last piece read, and its chunk's CRC before it
        self._after = (0, 0)                # the offset after that piece, and what its chunk had left then
        self._ended = False                 # the chunk after the last IDAT was met
        fh.seek(mark.offset)

    def _piece(self) -> bytes:
        """The next compressed bytes, PIECE at most and of one chunk; b"" when no IDAT chunk follows. A chunk's
        CRC is checked before its last bytes are handed on."""
        while not self._left:               # between two chunks: the next one's length and type
            if self._ended:
                return b""
            head = self._fh.read(8)
            if len(head) < 8:
                raise ValueError(f"{self._url}: the file ends inside its image data, at byte {self._offset}")
            if head[4:] != b"IDAT":
                self._ended = True
                return b""
            self._offset += 8
            self._left, self._crc = int.from_bytes(head[:4], "big"), zlib.crc32(b"IDAT")
            if not self._left:
                self._check()
        piece = self._fh.read(min(PIECE, self._left))
        if not piece:
            raise ValueError(f"{self._url}: the file ends inside an IDAT chunk, at byte {self._offset}")
        self._last, self._before = piece, self._crc
        self._offset += len(piece)
        self._left -= len(piece)
        self._crc = zlib.crc32(piece, self._crc)
        self._after = (self._offset, self._left)
        if not self._left:
            self._check()
        return piece

    def _check(self) -> None:
        """The CRC that ends the chunk just read."""
        crc = self._fh.read(4)
        if len(crc) < 4 or int.from_bytes(crc, "big") != self._crc:
            raise ValueError(f"{self._url}: the IDAT chunk ending at byte {self._offset} fails its CRC")
        self._offset += 4

    def take(self, n: int) -> bytes:
        """The next n inflated bytes."""
        parts, need = [], n
        while need:
            fed = self._tail or self._piece()
            try:
                got = self._z.decompress(fed, need)
            except zlib.error as e:
                raise ValueError(f"{self._url}: the image data does not inflate near byte {self._offset}: "
                                 f"{e}") from e
            self._tail = self._z.unconsumed_tail
            if not got and (not fed or self._z.eof):
                raise ValueError(f"{self._url}: the image data ends before the rows its header announces do")
            parts.append(got)
            need -= len(got)
        return b"".join(parts)

    def mark(self, row: int, above: bytes) -> _Mark:
        """Where the stream is now, between two rows: `row` comes next and `above` is the row before it."""
        back = len(self._tail)
        if not back:
            return _Mark(row, self._z.copy(), self._offset, self._left, self._crc, above)
        end, left = self._after             # the tail is the end of the last piece: back into its chunk
        crc = zlib.crc32(self._last[:-back], self._before)
        return _Mark(row, self._z.copy(), end - back, left + back, crc, above)


def _header(io: IO, url: str) -> bytes:
    """The first HEADER bytes of the file, without reading the rest of it when ranges allow."""
    try:
        with io.open(url) as fh:                    # a plain url or a stored member: one range read
            return fh.read(HEADER)
    except NeedsFetch:
        pass
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))     # "::" in the path, as io splits it
    if i >= 0:                                      # a deflated member: inflate its start through the zip
        zip_url, member = url[:i], url[i + 2:]
        try:
            zf = io.open(zip_url)
            try:
                with ZipFile(zf) as z, z.open(member) as fh:
                    return fh.read(HEADER)
            finally:
                zf.close()
        except NeedsFetch:
            pass
    with open(io.fetch(url), "rb") as fh:           # a server without Range: the whole file, staged
        return fh.read(HEADER)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(data, zlib.crc32(kind)).to_bytes(4, "big")


def _span(k: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The part lo:hi of an axis of length n that the index k touches, and k as an index into that part."""
    if not isinstance(k, slice):
        i = range(n)[k]                             # a negative index counted from the end; IndexError outside
        return i, i + 1, 0
    r = range(n)[k]
    if not r:
        return 0, 0, slice(0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Image:
    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        head = _header(io, url)
        if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
            raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
        width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", head[16:29])
        if colour == 3:
            raise ValueError(f"{url}: a palette PNG ({depth}-bit indices); this snippet reads grey, RGB and "
                             "alpha PNGs of 8 or 16 bits")
        if colour not in SAMPLES or not width or not height:
            raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}, {width}x{height} is not a "
                             "valid PNG header")
        if depth not in (8, 16):
            raise ValueError(f"{url}: a {depth}-bit PNG, whose pixels are packed several to a byte; this "
                             "snippet reads PNGs of 8 or 16 bits")
        if interlace:
            raise ValueError(f"{url}: an interlaced (Adam7) PNG stores its rows in seven passes, not in "
                             "order, so a region of it cannot be read without decoding the whole image; "
                             "this snippet reads non-interlaced PNGs")
        self._width, self._height, self._depth, self._colour = width, height, depth, colour
        self._samples = SAMPLES[colour]
        self._pixel = self._samples * depth // 8        # bytes of one pixel
        self._line = 1 + width * self._pixel            # bytes of one scanline inflated: its filter, its pixels
        self._every = max(-(-height // MARKS), -(-BAND // self._line))     # rows of a band, and between marks
        self._marks: list[_Mark] = []                   # _marks[i] is at row i * _every, as far as was read
        self._held = 0                                  # bytes the marks hold, about
        self._fh: BinaryIO | None = None
        self.axes = "yx" if self._samples == 1 else "cyx"
        self.shape = (height, width) if self._samples == 1 else (self._samples, height, width)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self._stored = np.dtype(">u2" if depth == 16 else np.uint8)     # a sample as the file stores it
        self.voxel_size_nm = None       # a pHYs chunk is a print density more often than a pixel size
        self.access = "file"            # the file is staged whole, and a region costs inflating down to it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, rows = _span(region.get("y", slice(None)), self._height)
        x0, x1, cols = _span(region.get("x", slice(None)), self._width)
        block = self._block(y0, y1, x0, x1)[rows, cols]         # (rows, columns, samples) without the int axes
        if self._samples == 1:
            return np.array(block[..., 0])
        c = region.get("c", slice(None))
        return np.array(np.moveaxis(block[..., c], -1, 0) if isinstance(c, slice) else block[..., c])

    def _block(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 as (rows, columns, samples): from the last block read when it holds
        them (the three channels of one crop are three reads), decoded otherwise."""
        for image, top, bottom, left, right, block in _kept:
            if image is self and top <= y0 and y1 <= bottom and left <= x0 and x1 <= right:
                return block[y0 - top:y1 - top, x0 - left:x1 - left]
        block = self._decode(y0, y1, x0, x1)
        _kept.clear()
        if block.nbytes <= KEEP:
            _kept.append((self, y0, y1, x0, x1, block))
        return block

    def _file(self) -> BinaryIO:
        """The file, opened at the first read and kept: opening a stored member again costs a request."""
        if self._fh is None:
            try:
                self._fh = self._io.open(self._url)     # a plain url or a stored member: ranges, as far as is read
            except NeedsFetch:                          # a deflated member, or a server without Range: staged whole
                self._fh = open(self._io.fetch(self._url), "rb")
        return self._fh

    def _start(self, fh: BinaryIO) -> _Mark:
        """The mark of row 0: the first IDAT chunk."""
        offset = 8
        while True:
            fh.seek(offset)
            head = fh.read(8)
            length, kind = int.from_bytes(head[:4], "big"), head[4:]
            if len(head) < 8 or kind == b"IEND":
                raise ValueError(f"{self._url}: a PNG without image data (no IDAT chunk)")
            if kind == b"IDAT":
                return _Mark(0, zlib.decompressobj(), offset, 0, 0, None)
            offset += 12 + length

    def _decode(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.empty((y1 - y0, x1 - x0, self._samples), self.dtype)
        if not out.size:
            return out
        every, at = self._every, y0 // self._every      # the read starts at the mark of row at * every
        fh = self._file()
        if not self._marks:
            self._marks.append(self._start(fh))
        mark = self._marks[min(at, len(self._marks) - 1)]
        stream, row, above = _Stream(fh, mark, self._url), mark.row, mark.above
        while row < at * every:     # rows no read has reached: whole bands, for the row each one ends on
            above = self._unfilter(stream.take(every * self._line), above, every - 1, self._width).tobytes()
            row += every
            if row == len(self._marks) * every:
                self._marks.append(stream.mark(row, above))
                self._held += len(above) + STATE
        above = above and above[:x1 * self._pixel]
        while row < y1:             # the region's bands, cut at its last column
            n = min(every, y1 - row)
            first = max(y0 - row, 0)
            pixels = self._unfilter(stream.take(n * self._line), above, first, x1)
            out[row + first - y0:row + n - y0] = pixels[:, x0:]
            above = pixels[-1].tobytes()
            row += n
        if self in _marked:
            _marked.remove(self)
        _marked.append(self)
        while len(_marked) > 1 and sum(image._held for image in _marked) > BUDGET:
            _marked.pop(0)._forget()
        return out

    def _forget(self) -> None:
        self._marks, self._held = [], 0

    def _unfilter(self, band: bytes, above: bytes | None, first: int, width: int) -> np.ndarray:
        """The band's rows from `first` on and its first `width` columns, as (rows, width, samples) in the
        file's byte order. `band` is whole inflated scanlines and `above` the unfiltered row above the first
        of them, as wide as `width` at least."""
        lines = np.frombuffer(band, np.uint8).reshape(-1, self._line)
        if int(lines[:, 0].max()) > 4:
            raise ValueError(f"{self._url}: a scanline starts with filter type {int(lines[:, 0].max())}; PNG "
                             "has 0 to 4, so the image data is not what its header says")
        cut = width * self._pixel
        free = np.flatnonzero(lines[:first + 1, 0] <= 1)    # filters None and Sub do not read the row above,
        start = int(free[-1]) if free.size else 0           # so unfiltering can start at the last such row
        lead = b"" if free.size or above is None else b"\0" + above[:cut]      # or with the row above, as it is
        data = lead + lines[start:, :1 + cut].tobytes()
        rows = len(lines) - start + bool(lead)
        png = b"".join((SIGNATURE,
                        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, rows, self._depth, self._colour, 0, 0, 0)),
                        _chunk(b"IDAT", zlib.compress(data, 0)), _chunk(b"IEND", b"")))
        pixels = np.asarray(imagecodecs.png_decode(png))
        if pixels.size != rows * width * self._samples or pixels.dtype != self.dtype:
            raise ValueError(f"{self._url}: rows decoded as {pixels.dtype} {pixels.shape}, not as {rows} rows "
                             f"of {width} pixels of {self._samples} {self.dtype} samples")
        pixels = pixels.reshape(rows, width, self._samples)[first - start + bool(lead):]
        return pixels.astype(self._stored, copy=False)


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"the urls name {len(urls)} files; this snippet reads one PNG per array, so bind each "
                         f"image as its own raw or label entry: {urls[:20]}")
    return _Image(io, urls[0])
