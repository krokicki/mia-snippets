"""A numbered series of single-page grey TIFF files over HTTP, one file per z plane, as zyx, where every file is
checked against its own header before a pixel of it is used.

Each url is a plain file url or a glob over an HTTP directory index (`<dir url>/::<glob>`); `io.expand` resolves
it. The files of one glob are ordered by the numbers in their names (image2.tif before image10.tif), the urls
are concatenated in binding order, and z is the position in that list.

It is written for a host that drops and cuts connections over a pass of hundreds of files:

- a file is opened only as far as its header says it reaches. The header, the first IFD, every tag value kept
  outside the IFD and every strip or tile must lie inside the size the handle reports; a file that ends before one
  of them is a `ShortFile`, which names the url, the size seen and the offset wanted, and never a TIFF without
  pages handed on to fail somewhere else;
- every step that makes requests is tried again when it fails in transit (a timeout, a dropped or cut connection,
  a proxy or gateway error, a 5xx or 429 answer), 8 times over more than three minutes, and a short file is opened
  again like one; a step that still fails raises an error that names its url.
"""
import re
import struct
import time
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COUNTER = re.compile(r"\d+(?=\D*$)")     # the last digit run of the file name
DIGITS = re.compile(r"(\d+)")
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a step that failed in transit
SHORT_TRIES = 4                          # opens of a file that is shorter than its header says, WAITS apart
JPEG = (6, 7, 33007, 34892)              # compressions whose strips need the page's tables: decoded by tifffile
# bytes per value of each TIFF field type (TIFF 6.0 and BigTIFF); a type not listed is taken as 1 byte per value
TYPE_BYTES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
T = TypeVar("T")


class ShortFile(RuntimeError):
    """A file that ends before something its own header points at: received short, or cut where it is kept."""

    def __init__(self, url: str, size: int, what: str, offset: int, end: int, tries: int = 1):
        again = f"; the same on each of {tries} opens" if tries > 1 else ""
        super().__init__(f"{url}: short file: {size} bytes came, but its {what} is at offset {offset} and ends "
                         f"at byte {end}{again}. The file was cut in transit or where it is cached; compare the "
                         "size with the directory listing's")
        self.url, self.size, self.what, self.offset, self.end = url, size, what, offset, end


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit, and up to SHORT_TRIES times in all
    while the file it opens is short; any other error is raised at once. What still fails names `url`."""
    started, shorts = time.monotonic(), 0
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except ShortFile as e:
            shorts += 1
            if shorts >= SHORT_TRIES or attempt == len(WAITS):
                raise ShortFile(e.url, e.size, e.what, e.offset, e.end, shorts) from None
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError: not transient
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _exact(fh: BinaryIO, offset: int, n: int) -> bytes:
    """Bytes [offset, offset + n) of the handle; the caller has checked that they lie inside its size."""
    fh.seek(offset)
    data = b""
    while len(data) < n:
        more = fh.read(n - len(data))
        if not more:
            break
        data += more
    return data


def _check_header(fh: BinaryIO, url: str) -> int:
    """The size the handle reports, after checking that the TIFF header, the first IFD and every tag value kept
    outside the IFD lie inside it. Raises ShortFile for the one that reaches furthest past the end."""
    size = fh.seek(0, 2)
    if size < 8:
        raise ShortFile(url, size, "TIFF header", 0, 8)
    head = _exact(fh, 0, min(size, 16))
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    version = struct.unpack(f"{order}H", head[2:4])[0] if order else None
    if version == 42:
        ifd, count_fmt, entry_fmt, inline = struct.unpack(f"{order}I", head[4:8])[0], "H", "HHII", 4
    elif version == 43 and size >= 16:
        ifd, count_fmt, entry_fmt, inline = struct.unpack(f"{order}Q", head[8:16])[0], "Q", "HHQQ", 8
    elif version == 43:
        raise ShortFile(url, size, "BigTIFF header", 0, 16)
    else:
        raise ValueError(f"{url}: not a TIFF: {size} bytes that start with {head[:8]!r}")
    if ifd == 0:
        raise ValueError(f"{url}: a TIFF whose header names no first IFD (offset 0): it holds no page")
    count_bytes, entry_bytes = struct.calcsize(f"={count_fmt}"), struct.calcsize(f"={entry_fmt}")
    if ifd + count_bytes > size:
        raise ShortFile(url, size, "first IFD", ifd, ifd + count_bytes)
    n = struct.unpack(f"{order}{count_fmt}", _exact(fh, ifd, count_bytes))[0]
    end = ifd + count_bytes + n * entry_bytes + inline       # the entries and the offset of the next IFD
    if end > size:
        raise ShortFile(url, size, f"first IFD ({n} tags)", ifd, end)
    entries = _exact(fh, ifd + count_bytes, n * entry_bytes)
    worst: tuple[int, int, int] | None = None                # (end, offset, tag) of the value that reaches furthest
    for i in range(n):
        tag, kind, count, value = struct.unpack_from(f"{order}{entry_fmt}", entries, i * entry_bytes)
        nbytes = count * TYPE_BYTES.get(kind, 1)
        if nbytes > inline and value + nbytes > size and (worst is None or value + nbytes > worst[0]):
            worst = (value + nbytes, value, tag)
    if worst is not None:
        raise ShortFile(url, size, f"value of tag {worst[2]}", worst[1], worst[0])
    fh.seek(0)
    return size


class _File:
    """One file of the series, open and checked: its handle, its TIFF, its one page and the size seen."""

    def __init__(self, fh: BinaryIO, tif: tifffile.TiffFile, page: tifffile.TiffPage, size: int):
        self.fh, self.tif, self.page, self.size = fh, tif, page, size

    def close(self) -> None:
        try:
            self.tif.close()
        finally:
            self.fh.close()


class _Series:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._page_shape: tuple[int, ...] = ()
        self._file_dtype = np.dtype("uint8")
        self._page_shape, self._file_dtype, by_rows = _retry(self._probe, urls[0])
        nz, (ny, nx) = len(urls), self._page_shape
        self.shape: tuple[int, ...] = (nz, ny, nx) if nz > 1 else (ny, nx)
        self.axes = "zyx" if nz > 1 else "yx"
        self.dtype = self._file_dtype
        self.voxel_size_nm = None       # plain TIFF resolution tags describe print size, not pixels
        self.access = "chunk" if by_rows else "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self.shape[0])[sel]]
            return np.stack(planes) if planes else np.empty((0, *self._page_shape), self.dtype)[:, y, x]
        return self._plane(range(self.shape[0])[sel], y, x)     # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        return _retry(lambda: self._file_plane(k, y, x), self._urls[k])

    def _probe(self) -> tuple[tuple[int, ...], np.dtype, bool]:
        """(page shape, dtype, rows readable a few at a time) from the first file's header and IFD."""
        f = self._opened(0)
        try:
            ny = f.page.shape[0]
            strips = self._strips(f.page)
            return tuple(f.page.shape), np.dtype(f.page.dtype), strips is not None and (strips[1] or strips[0] < ny)
        finally:
            f.close()

    def _opened(self, k: int) -> _File:
        try:
            return self._open(k, True)
        except NeedsFetch:      # a server that ignores Range: stage the whole file
            return self._open(k, False)

    def _open(self, k: int, ranged: bool) -> _File:
        """File k, open by range (or staged whole when `ranged` is false or the host gives no size), and checked:
        nothing its header, IFD or strip table points at lies beyond the size seen."""
        url = self._urls[k]
        fh: BinaryIO | None = None
        if ranged:
            try:
                fh = self._io.open(url)
            except NeedsFetch:      # no Content-Length: stage the whole file
                pass
        if fh is None:
            fh = open(self._io.fetch(url), "rb")
        tif = None
        try:
            size = _check_header(fh, url)
            tif = tifffile.TiffFile(fh)
            page = self._page(tif, k)
            ends = [(o + c, o, i) for i, (o, c) in enumerate(zip(page.dataoffsets, page.databytecounts))]
            end, offset, i = max(ends, default=(0, 0, 0))
            if end > size:
                raise ShortFile(url, size, f"{'tile' if page.is_tiled else 'strip'} {i} of {len(ends)}", offset, end)
            return _File(fh, tif, page, size)
        except BaseException:
            try:
                if tif is not None:
                    tif.close()
            finally:
                fh.close()
            raise

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        url = self._urls[k]
        if len(tif.pages) == 0 or len(tif.series) == 0:
            raise ValueError(f"{url}: tifffile finds {len(tif.pages)} page(s) and {len(tif.series)} series in a "
                             "file whose first IFD lies inside it; not a TIFF this snippet reads")
        s = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX":
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(tif.pages)} page(s) in "
                             f"{len(tif.series)} series; this snippet reads a series of files that are each one "
                             "single-page grey YX TIFF (a lone multi-page stack is read by tiff-series-glob)")
        page = tif.pages[0]
        if page.dtype is None:
            raise ValueError(f"{url}: tifffile has no dtype for {page.bitspersample}-bit samples of format "
                             f"{page.sampleformat}")
        if k > 0 and (tuple(page.shape) != self._page_shape or np.dtype(page.dtype) != self._file_dtype):
            raise ValueError(f"{url}: {page.dtype} {tuple(page.shape)} differs from the first file's "
                             f"{self._file_dtype} {self._page_shape}; all files of one series must agree")
        return page

    @staticmethod
    def _strips(page: tifffile.TiffPage) -> tuple[int, bool] | None:
        """(rows per strip, stored raw) when the page is plain strips in row order that can be read one by one;
        None for tiles, JPEG and anything unusual, which tifffile decodes as a whole page."""
        ny, nx = page.shape
        if page.is_tiled or page.compression in JPEG or page.samplesperpixel != 1 or ny == 0 or nx == 0:
            return None
        rps = max(1, min(int(page.rowsperstrip), ny))
        offsets, counts = page.dataoffsets, page.databytecounts
        if len(offsets) != -(-ny // rps) or len(counts) != len(offsets) or not all(c > 0 for c in counts):
            return None
        row_bytes = nx * np.dtype(page.dtype).itemsize
        raw = (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
               and page.bitspersample == np.dtype(page.dtype).itemsize * 8
               and all(c == (min(ny, (i + 1) * rps) - i * rps) * row_bytes for i, c in enumerate(counts)))
        return rps, raw

    def _file_plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        try:
            return self._read_file(k, y, x, True)
        except NeedsFetch:      # a server that ignores Range: stage the whole file
            return self._read_file(k, y, x, False)

    def _read_file(self, k: int, y: int | slice, x: int | slice, ranged: bool) -> np.ndarray:
        ny, nx = self._page_shape
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        f = self._open(k, ranged)
        try:
            strips = self._strips(f.page)
            if strips is None:
                block = np.asarray(f.page.asarray())[lo:hi]
            else:
                block = self._rows(f, k, lo, hi, *strips)
        finally:
            f.close()
        block = block.astype(self.dtype, copy=False)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]

    def _rows(self, f: _File, k: int, lo: int, hi: int, rps: int, raw: bool) -> np.ndarray:
        """Rows [lo, hi) of the page from the strips that hold them: the rows' own bytes of a raw strip, the whole
        of a compressed one."""
        ny, nx = self._page_shape
        page, url = f.page, self._urls[k]
        stored = np.dtype(page.dtype).newbyteorder(f.tif.byteorder)
        out = np.empty((hi - lo, nx), stored if raw else np.dtype(page.dtype))
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top, bottom = i * rps, min(ny, (i + 1) * rps)
            a, b = max(lo, top), min(hi, bottom)
            offset, count = page.dataoffsets[i], page.databytecounts[i]
            if raw:
                offset, count = offset + (a - top) * nx * stored.itemsize, (b - a) * nx * stored.itemsize
            data = _exact(f.fh, offset, count)
            if len(data) != count:      # the size said the strip is there: the handle gave less than it reports
                raise ShortFile(url, f.size, f"strip {i} (read gave {len(data)} of {count} bytes)", offset,
                                offset + count)
            if raw:
                out[a - lo:b - lo] = np.frombuffer(data, stored).reshape(b - a, nx)
                continue
            segment = page.decode(data, i)[0]
            if segment is None or segment.size != (bottom - top) * nx:
                raise ValueError(f"{url}: strip {i} decodes to {None if segment is None else segment.shape}, not "
                                 f"rows {top}-{bottom - 1} of width {nx}")
            out[a - lo:b - lo] = segment.reshape(bottom - top, nx)[a - top:b - top]
        return out


def _natural(url: str) -> list[tuple[int, str]]:
    """Sort key that compares the digit runs of a name as numbers: image2.tif < image10.tif."""
    return [(int(part), "") if part.isdigit() else (-1, part) for part in DIGITS.split(url)]


def _counter(url: str) -> int | None:
    """The number of a file in its series: the last digit run of the file name, or None without one."""
    m = COUNTER.search(url, url.rfind("/") + 1)
    return int(m.group()) if m else None


def _files(src: Source, io: IO, count: int | None) -> list[str]:
    """The planes' file urls in z order: each url's files in number order, the urls in binding order."""
    files: list[str] = []
    for url in src.urls:
        files += sorted(_retry(lambda: io.expand(url), url), key=_natural)
    if not files:
        raise ValueError("tiff-series-glob-checked-i584 needs at least one url")
    if len(set(files)) != len(files):
        raise ValueError("the urls name the same file twice")
    if count is not None and len(files) != count:
        raise ValueError(f"the urls stand for {len(files)} files ({files[0]} ... {files[-1]}), params.count "
                         f"says {count}")
    if len(files) > 1:
        # the order check: a folder out of place in the binding would shuffle z silently
        numbers = [_counter(f) for f in files]
        for a, b, fa, fb in zip(numbers, numbers[1:], files, files[1:]):
            if a is None or b is None:
                raise ValueError(f"{fa if a is None else fb}: no number in the file name to order the series by")
            if b <= a:
                raise ValueError(f"{fb} (number {b}) follows {fa} (number {a}): the file numbers must increase "
                                 "along the urls; put the urls in series order")
    return files


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
        raise ValueError(f"params.count must be an integer, got {count!r}")
    return _Series(io, _files(src, io, count))
