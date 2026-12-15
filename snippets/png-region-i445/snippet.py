"""One PNG image per array, read by region: a PNG too large to decode whole (a slide exported at full size).

A PNG has no index: its pixels are one zlib stream of filtered rows, and a row is unfiltered from the row above
it. So the file is read in cells of whole rows (about 32 MB inflated each). The first read that reaches a cell
inflates the stream up to it and keeps, at each cell's first row, what resuming there takes: the place in the
file, a copy of the inflater and the unfiltered row above. A later read inflates only the cells its rows are in,
from their marks. The rows of a cell are unfiltered by libpng, as a small PNG made of the row above and the
filtered rows as they are, cut to the columns the region ends at and started at the last row at or above the
region whose filter does not look at the row above. Memory holds the marks, a few cells and the region; the
whole image is never decoded at once.

`open_array` reads the first 33 bytes (the IHDR chunk), for a deflated zip member by inflating just the start
of it through the zip; the file is fetched (a deflated member) or opened by range at the first `read`. A host
that answers 429 Too Many Requests is waited on and asked again, a few times, before the error is raised.
"""
import time
import zlib
from dataclasses import dataclass
from io import BufferedReader
from typing import Any, BinaryIO, Callable, TypeVar
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                             # signature (8) + IHDR chunk (4 length, 4 type, 13 data, 4 crc)
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}      # PNG colour type -> samples per pixel: grey, RGB, grey+alpha, RGBA
CELL = 32 << 20                         # inflated bytes of one cell of rows, about: what one read decodes at least
MARKS = 64 << 20                        # bytes one file's marks may take, about: cells grow to stay within it
INFLATER = 1 << 17                      # what a copy of the inflater takes (its 32 KiB window, its state, a tail)
PIECE = 1 << 16                         # compressed bytes handed to the inflater at a time
CELLS = 128 << 20                       # decoded cells kept, in bytes: a box is read once per channel
KEEP = 4                                # files whose marks are kept: the sampler draws several crops per file
WAITS = 3                               # times a 429 is waited out before it is raised
WAIT = 60.0                             # seconds to wait when the 429 names no Retry-After
LONGEST = 120.0                         # and the longest one wait may be, whatever Retry-After says
T = TypeVar("T")


def _patiently(call: Callable[[], T]) -> T:
    """`call()`, again after a wait when the host answers 429 Too Many Requests (zenodo.org allows 133 requests
    a minute, and a 1.8 GB member is 211 of them). `io` waits on a 429 itself, up to its own patience; this is
    for the 429 it then raises. The whole call is made again; what io cached of it (validators, a zip's
    directory, blocks) is not asked for twice. Any other error, and the 429 after WAITS waits, is raised as it
    came."""
    for left in range(WAITS, -1, -1):
        try:
            return call()
        except Exception as e:
            response = getattr(e, "response", None)     # httpx.HTTPStatusError carries it; snippets import no httpx
            if not left or getattr(response, "status_code", None) != 429:
                raise
            try:
                wait = float(response.headers.get("retry-after"))
            except (AttributeError, TypeError, ValueError):     # absent, or an HTTP date
                wait = WAIT
            time.sleep(min(max(wait, 0.0), LONGEST))
    raise AssertionError("unreachable")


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


@dataclass
class _Mark:
    """What resuming the file at a row takes."""
    pos: int            # file offset of the next compressed byte
    left: int           # bytes of its IDAT chunk from there on
    inflater: Any       # a zlib decompress object in the state it has there; copied for every use
    above: bytes        # the unfiltered row above, as the file's bytes (zeros above row 0)


class _Stream:
    """One PNG file's rows: its marks, one per cell of `step` rows, made as far as a read has reached."""

    def __init__(self, io: IO, url: str, width: int, height: int, depth: int, colour: int):
        self.io, self.url = io, url
        self._width, self._height, self._depth, self._colour = width, height, depth, colour
        self._pixel = SAMPLES[colour] * depth // 8             # bytes per pixel
        self._line = 1 + width * self._pixel                   # a filtered row: its filter type, then its bytes
        mark = self._line + INFLATER
        self.step = max(1, -(-CELL // self._line), -(-height * mark // MARKS))    # rows per cell
        self._fh: BinaryIO | None = None
        self._marks: list[_Mark] = []

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
        self._fh, self._marks = None, []

    def _file(self) -> BinaryIO:
        """The file, open: by range when the host and the container allow it, else fetched whole (a deflated
        member, which the dataset cache keeps). The first mark is where its first IDAT chunk starts."""
        if self._fh is None:
            def get() -> BinaryIO:
                try:        # io reads a range file in blocks of 1 MiB, whatever is asked for: ask for as much
                    return BufferedReader(self.io.open(self.url), 1 << 20)
                except NeedsFetch:
                    return open(self.io.fetch(self.url), "rb")
            self._fh = _patiently(get)
            try:
                pos = len(SIGNATURE)
                while True:
                    head = self._bytes(pos, 8)
                    if len(head) < 8 or head[4:] == b"IEND":
                        raise ValueError(f"{self.url}: a PNG without an IDAT chunk")
                    size = int.from_bytes(head[:4], "big")
                    if head[4:] == b"IDAT":
                        break
                    pos += 12 + size
            except BaseException:
                self.close()
                raise
            self._marks = [_Mark(pos + 8, size, zlib.decompressobj(), bytes(self._line - 1))]
        return self._fh

    def _bytes(self, pos: int, count: int) -> bytes:
        """`count` bytes of the open file from `pos` on, fewer at its end."""
        fh = self._fh
        assert fh is not None

        def get() -> bytes:
            fh.seek(pos)
            return fh.read(count)
        return _patiently(get)

    def _inflate(self, mark: _Mark, count: int) -> tuple[bytes, _Mark]:
        """The next `count` inflated bytes from `mark`, and where the stream then stands (its `above` unset)."""
        z, pos, left = mark.inflater.copy(), mark.pos, mark.left
        parts, need = [], count
        while need:
            if z.eof:
                raise ValueError(f"{self.url}: the image data ends {need} bytes before its {self._height} rows do")
            if not left:                            # the chunk's crc, then the next chunk's length and type
                head = self._bytes(pos, 12)
                if len(head) == 12 and head[8:] == b"IDAT":
                    pos, left = pos + 12, int.from_bytes(head[4:8], "big")
                    continue
                data = z.decompress(b"", need)      # no more IDAT chunks: what the inflater still holds
                if not data:
                    raise ValueError(f"{self.url}: the image data ends {need} bytes before its {self._height} "
                                     "rows do")
            else:
                piece = self._bytes(pos, min(left, PIECE))
                if not piece:
                    raise ValueError(f"{self.url}: the file ends inside an IDAT chunk, at byte {pos}")
                data = z.decompress(piece, need)
                unused = len(z.unconsumed_tail)     # output reached `need` before the piece was used up
                pos, left = pos + len(piece) - unused, left - len(piece) + unused
            parts.append(data)
            need -= len(data)
        return b"".join(parts), _Mark(pos, left, z, b"")

    def _unfilter(self, above: bytes, lines: np.ndarray, width: int) -> np.ndarray:
        """The first `width` pixels of filtered rows as (rows, width, samples), given the unfiltered row above
        them. libpng does it, on a PNG of one more row: the row above with filter type 0, then the rows as the
        file has them. A filtered byte depends on bytes to its left and above only, so the rows can be cut."""
        count = 1 + width * self._pixel
        rows = np.empty((len(lines) + 1, count), np.uint8)
        rows[0, 0] = 0
        rows[0, 1:] = np.frombuffer(above, np.uint8, count - 1)
        rows[1:] = lines[:, :count]
        ihdr = (width.to_bytes(4, "big") + len(rows).to_bytes(4, "big")
                + bytes([self._depth, self._colour, 0, 0, 0]))
        png = b"".join([SIGNATURE, _chunk(b"IHDR", ihdr), _chunk(b"IDAT", zlib.compress(rows, 0)),
                        _chunk(b"IEND", b"")])
        del rows
        image = np.asarray(imagecodecs.png_decode(png))
        want = np.dtype(np.uint16 if self._depth == 16 else np.uint8)
        if image.dtype != want or image.shape[:2] != (len(lines) + 1, width):
            raise ValueError(f"{self.url}: rows decoded as {image.dtype} {image.shape}, not {want} "
                             f"{(len(lines) + 1, width)}")
        return image.reshape(len(lines) + 1, width, -1)[1:]

    def cell(self, k: int, first: int, last: int, width: int) -> tuple[int, np.ndarray]:
        """Rows of cell `k`, (rows, columns, samples): at least its rows [first, last) and its first `width`
        columns, with the row of the cell that the array starts at. `first == last` reads nothing and only
        marks the next cell. Reading the cell the marks end at takes it whole, so that the next one is marked."""
        self._file()
        while len(self._marks) <= k:                # the cells before it, for their marks alone
            self.cell(len(self._marks) - 1, 0, 0, 0)
        rows = min(self.step, self._height - k * self.step)
        marking = k + 1 == len(self._marks) and (k + 1) * self.step < self._height
        wanted = first < last
        if marking:
            last, width = rows, self._width
        elif not wanted:
            return first, np.empty((0, width, SAMPLES[self._colour]), np.uint8)
        data, reached = self._inflate(self._marks[k], last * self._line)
        lines = np.frombuffer(data, np.uint8).reshape(last, self._line)
        kinds = lines[:, 0]
        if int(kinds.max()) > 4:
            raise ValueError(f"{self.url}: row {k * self.step + int(np.argmax(kinds > 4))} has filter type "
                             f"{int(kinds.max())}; the image data is not what the header says")
        # a row filtered with None (0) or Sub (1) does not look at the row above: start at the last such row
        # at or above the first row wanted (for a mark alone, the last row of the cell)
        free = np.flatnonzero(kinds[:(first if wanted else last - 1) + 1] <= 1)
        start = int(free[-1]) if free.size else 0
        above = bytes(self._line - 1) if free.size else self._marks[k].above
        image = self._unfilter(above, lines[start:], width)
        if marking:
            bottom = image[-1]
            reached.above = (bottom.astype(">u2") if self._depth == 16 else bottom).tobytes()
            self._marks.append(reached)
        return first, image[first - start:] if wanted else image[:0]


_streams: list[_Stream] = []                        # the last KEEP files read, shared by every array of the job
_cells: list[tuple[_Stream, int, int, np.ndarray]] = []     # decoded rows, newest last: (file, cell, first row, rows)


def _stream(io: IO, url: str, make: Callable[[], _Stream]) -> _Stream:
    for i, s in enumerate(_streams):
        if s.io is io and s.url == url:
            _streams.append(_streams.pop(i))
            return s
    _streams.append(make())
    for old in _streams[:-KEEP]:
        old.close()
        _cells[:] = [c for c in _cells if c[0] is not old]
    del _streams[:-KEEP]
    return _streams[-1]


def _rows(s: _Stream, k: int, first: int, last: int, width: int) -> np.ndarray:
    """Rows [first, last) of cell `k` of the file, at least `width` columns wide: kept ones when they cover it."""
    for i, (owner, cell, at, image) in enumerate(_cells):
        if owner is s and cell == k and at <= first and at + len(image) >= last and image.shape[1] >= width:
            _cells.append(_cells.pop(i))
            return image[first - at:last - at]
    at, image = s.cell(k, first, last, width)
    _cells[:] = [c for c in _cells if not (c[0] is s and c[1] == k)] + [(s, k, at, image)]
    while _cells and sum(c[3].nbytes for c in _cells) > CELLS:
        del _cells[0]
    return image[first - at:last - at]


def _span(index: int | slice, size: int, axis: str) -> tuple[range, bool]:
    """The indices a region names on an axis, and whether the axis is kept (a slice) or dropped (an int)."""
    if isinstance(index, slice):
        return range(*index.indices(size)), True
    i = int(index)
    if not -size <= i < size:
        raise IndexError(f"{axis}={i} is outside the axis, which has {size} entries")
    return range(i % size, i % size + 1), False


def _within(r: range, low: int) -> slice:
    """A non-empty range as a slice of an array that starts at index `low`."""
    stop = r[-1] - low + (1 if r.step > 0 else -1)
    return slice(r[0] - low, stop if stop >= 0 else None, r.step)


class _Image:
    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        head = _patiently(lambda: _header(io, url))
        if len(head) < HEADER or head[:8] != SIGNATURE or head[12:16] != b"IHDR":
            raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
        width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        depth, colour, interlace = head[24], head[25], head[28]
        if colour == 3:
            raise ValueError(f"{url}: a palette PNG; its rows are indices into a palette, which this snippet does "
                             "not read")
        if colour not in SAMPLES or depth not in (1, 2, 4, 8, 16) or not width or not height:
            raise ValueError(f"{url}: PNG colour type {colour}, bit depth {depth}, {width}x{height} is not a "
                             "valid PNG header")
        if depth < 8:
            raise ValueError(f"{url}: a {depth}-bit PNG; this snippet reads 8- and 16-bit samples")
        if interlace:
            raise ValueError(f"{url}: an interlaced PNG; its rows are stored in seven passes over the image, "
                             "which this snippet does not read by region")
        self._header = (width, height, depth, colour)
        n = SAMPLES[colour]
        self.axes = "yx" if n == 1 else "cyx"
        self.shape = (height, width) if n == 1 else (n, height, width)
        self.dtype = np.dtype(np.uint16 if depth == 16 else np.uint8)
        self.voxel_size_nm = None       # a pHYs chunk is a print density more often than a pixel size
        self.access = "file"            # the one file is the whole array, and a region costs the file up to its rows

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sizes = dict(zip(self.axes, self.shape))
        spans = {k: _span(region.get(k, slice(None)), sizes[k], k) for k in "cyx" if k in sizes}
        (ys, _), (xs, _) = spans["y"], spans["x"]
        cs = spans["c"][0] if "c" in spans else range(1)
        out = np.empty((len(cs), len(ys), len(xs)), self.dtype)
        if out.size:
            self._fill(out, cs, ys if ys.step > 0 else ys[::-1], xs)
            if ys.step < 0:
                out = out[:, ::-1]
        # the axes as the file has them, (c, y, x); an axis the region names by an int is dropped
        return out[tuple(slice(None) if spans.get(k, (None, False))[1] else 0 for k in "cyx")]

    def _fill(self, out: np.ndarray, cs: range, up: range, xs: range) -> None:
        """The pixels of (cs, up, xs) into `out` (c, y, x), one cell of rows at a time; `up` ascends."""
        s = _stream(self._io, self._url, lambda: _Stream(self._io, self._url, *self._header))
        x_low, width = min(xs[0], xs[-1]), max(xs[0], xs[-1]) + 1
        columns, samples = _within(xs, x_low), _within(cs, 0)
        for k in range(up[0] // s.step, up[-1] // s.step + 1):
            base = k * s.step
            j0 = max(0, -(-(base - up[0]) // up.step))                 # the rows of `up` inside this cell
            j1 = min(len(up), -(-(base + s.step - up[0]) // up.step))
            if j0 >= j1:
                continue
            first, last = up[j0] - base, up[j1 - 1] - base + 1
            image = _rows(s, k, first, last, width)[::up.step, x_low:width]
            out[:, j0:j1] = np.moveaxis(image[:, columns, samples], 2, 0)


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 1:
        raise ValueError(f"the urls name {len(urls)} files; this snippet reads one PNG per array, so bind each "
                         "image as its own raw or label entry: " + ", ".join(urls[:20])
                         + (", ..." if len(urls) > 20 else ""))
    return _Image(io, urls[0])
