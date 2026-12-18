"""One plain multi-page TIFF at an http URL, written by tifffile with a shaped description
(`{"shape": [600, 860, 2020]}`): every page is one z plane, in file order, as zyx.

Opening costs the first IFD and the description, whatever the file holds: z is the first number of the stated
shape, y, x and the dtype are page 0's. Nothing else is asked for until the first read, which decides by how
page 0 is stored:

- pages stored raw (no compression; an uncompressed crop of 4 to 50 GB) are read by range, only the rows asked
  for, from each page's own strip table. The file is never staged;
- pages stored compressed (deflate masks whose IFDs lie between the compressed pages, so that finding page k by
  range means a request for nearly every block before it) are staged whole with `io.fetch` on the first read
  and read from the local copy, only the strips a read covers.

The pages are then counted and compared with the z the description states, and every page read is compared
with page 0.

Every request is tried again when it fails in transit (a timeout, a dropped or cut connection, a proxy or
gateway error, a 5xx or 429 answer), 8 times over more than three minutes: the size request, each range read,
and the staging of a whole file. An error that stays names the url.
"""
import json
import re
import time
from io import RawIOBase
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-shaped-pages-i676"
WAITS = (2, 4, 8, 16, 32, 64, 64)        # seconds before each further try of a request that failed in transit
JPEG = (6, 7, 33007, 34892)              # compressions whose strips need the page's tables: decoded by tifffile
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")      # the shaped description of tifffile before 2018
TABLES = 1024                            # strip tables kept of a file read by range, one per page
T = TypeVar("T")


class TransitFailure(RuntimeError):
    """A request that still failed in transit after its last try; the message names the url and the last error."""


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
    """`step()`, tried again after each of WAITS while it fails in transit; any other error (the byte cap, a
    host that is not allowed, a 404, NeedsFetch) is raised at once. What still fails names `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


class _Ranged(RawIOBase):
    """The handle `io.open` gave for `url`, with every read tried again when it fails in transit, so that
    tifffile never sees a request fail halfway through an IFD. A read gives all it was asked for or raises."""

    def __init__(self, fh: BinaryIO, url: str):
        self._fh, self._url, self._pos = fh, url, 0
        self._size = fh.seek(0, 2)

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

    def read(self, n: int | None = -1) -> bytes:
        start = self._pos
        end = self._size if n is None or n < 0 else min(self._size, start + n)
        if end <= start:
            return b""
        data = _retry(lambda: self._exact(start, end), self._url)
        self._pos = end
        return data

    def readall(self) -> bytes:
        return self.read()

    def readinto(self, b) -> int:
        m = memoryview(b).cast("B")
        data = self.read(len(m))
        m[:len(data)] = data
        return len(data)

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()

    def _exact(self, start: int, end: int) -> bytes:
        self._fh.seek(start)
        data = b""
        while len(data) < end - start:
            more = self._fh.read(end - start - len(data))
            if not more:
                raise ValueError(f"{self._url}: {len(data)} of the {end - start} bytes at offset {start} came, "
                                 f"inside the {self._size} bytes the file is said to have")
            data += more
        return data


class _Stack:
    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        self._tif: tifffile.TiffFile | None = None      # the file that reads go to, from the first read on
        self._fh: BinaryIO | None = None                # its handle, when it is read by range
        self._local: Path | None = None                 # the staged copy, once there is one
        self._tables: dict[int, tuple[int, np.ndarray]] = {}
        try:
            self._describe()
        except NeedsFetch:      # no size, or a host that ignores Range: nothing is known before the whole file
            self._local = _retry(lambda: io.fetch(url), url)
            self._describe()
        self.voxel_size_nm = None       # a shaped description states none; resolution tags describe print size

    def __del__(self) -> None:          # the harness never closes arrays; the handles go with the array
        if getattr(self, "_tif", None) is not None:
            _close(self._tif, self._fh)

    def _open(self) -> tuple[tifffile.TiffFile, BinaryIO | None]:
        """The TIFF and the handle to close with it: the staged copy when there is one, else by range."""
        fh = None
        try:
            if self._local is not None:
                return tifffile.TiffFile(self._local), None
            fh = _Ranged(_retry(lambda: self._io.open(self._url), self._url), self._url)
            return tifffile.TiffFile(fh), fh
        except tifffile.TiffFileError as e:
            if fh is not None:
                fh.close()
            raise ValueError(f"{self._url}: {e}") from e

    def _describe(self) -> None:
        """Shape, dtype and how the pages are stored, from the first IFD and its description alone."""
        tif, fh = self._open()
        try:
            page = tif.pages[0]
            url = self._url
            has = (f"page 0 {tuple(page.shape)} {page.axes!r} {page.dtype}, compression "
                   f"{getattr(page.compression, 'name', page.compression)}")
            if page.dtype is None or len(page.shape) != 2 or page.samplesperpixel != 1:
                raise ValueError(f"{url}: {has}: {NAME} reads grey pages of y x pixels; tiff-zip-member-i566 "
                                 "reads colour and channels")
            orientation = page.tags.get("Orientation")
            if orientation is not None and int(orientation.value) != 1:
                raise ValueError(f"{url}: Orientation tag {int(orientation.value)} ({has}): {NAME} gives the "
                                 "rows as stored; tiff-zip-member-i566 turns such a file the right way up")
            stated = _stated(page, url, has)
            if len(stated) not in (2, 3) or tuple(stated[-2:]) != tuple(page.shape):
                raise ValueError(f"{url}: the shaped description states shape {list(stated)} and {has}: not "
                                 f"[z, y, x] or [y, x] with page 0 as its plane. {NAME} reads a stack of z "
                                 "planes; tiff-zip-member-i566 reads channels, samples and time points")
            self._page_shape: tuple[int, int] = (int(page.shape[0]), int(page.shape[1]))
            self._stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)     # as the file holds it
            self.dtype = np.dtype(page.dtype)                                    # the file's own, native order
            self._nz = stated[0] if len(stated) == 3 else 1
            self.shape: tuple[int, ...] = tuple(stated)
            self.axes = "zyx" if len(stated) == 3 else "yx"
            self._raw = _raw_strips(page) is not None
            # chunk: rows by range. file: the whole file comes with the first read (or came, without a size)
            self.access = "chunk" if self._raw and self._local is None else "file"
        finally:
            _close(tif, fh)

    def _file(self) -> tifffile.TiffFile:
        """The file that reads go to, opened at the first read: a compressed file is staged whole first, and the
        pages are counted against the z the description states."""
        if self._tif is None:
            if not self._raw and self._local is None:
                self._local = _retry(lambda: self._io.fetch(self._url), self._url)
            tif, fh = self._open()
            try:
                self._count(tif)
            except BaseException:
                _close(tif, fh)
                raise
            self._tif, self._fh = tif, fh
        return self._tif

    def _count(self, tif: tifffile.TiffFile) -> None:
        """Raises ValueError when the file does not have the z pages its description states. A staged file's
        IFDs are walked on disk. A file read by range is counted when its IFDs lie together behind the planes
        (as tifffile writes an uncompressed stack: one IFD, the planes, the other IFDs), which is when what
        follows the second IFD is too short to hold the other planes: the walk then costs the end of the file.
        IFDs that lie between the planes would cost a request each, so such a file is not counted, and a page
        that is missing raises when it is read."""
        counted: int | str | None
        if self._local is not None:
            counted = len(tif.pages)
        else:
            try:
                second = tif.pages[1]
            except IndexError:
                second = None
            others = (self._nz - 1) * self._page_shape[0] * self._page_shape[1] * self._stored.itemsize
            if second is None:
                counted = 1
            elif self._nz == 1:
                counted = "more than one"
            else:
                counted = len(tif.pages) if tif.filehandle.size - second.offset < others else None
        if counted is not None and counted != self._nz:
            raise ValueError(f"{self._url}: the shaped description states shape {list(self.shape)}, "
                             f"{self._nz} z plane(s), and the file has {counted} page(s)")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self._nz)[sel]]
            return np.stack(planes) if planes else np.empty((0, *self._page_shape), self.dtype)[:, y, x]
        return self._plane(range(self._nz)[sel], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        ny, nx = self._page_shape
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        tif = self._file()
        block = self._raw_rows(tif, k, lo, hi) if self._raw else self._decoded_rows(tif, k, lo, hi)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        """Page k, which must be a plane like page 0."""
        try:
            page = tif.pages[k]
        except IndexError:
            raise ValueError(f"{self._url}: no page {k}: the shaped description states shape "
                             f"{list(self.shape)} and the file has fewer than {k + 1} pages") from None
        if tuple(page.shape) != self._page_shape or page.dtype != self.dtype:
            raise ValueError(f"{self._url}: page {k} is {tuple(page.shape)} {page.dtype}, page 0 "
                             f"{self._page_shape} {self.dtype}: the pages are not planes of one stack")
        return page

    def _raw_rows(self, tif: tifffile.TiffFile, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of page k, stored raw: the rows' own bytes, bytes that follow each other in one read."""
        ny, nx = self._page_shape
        if k not in self._tables:
            page = self._page(tif, k)
            rps = _raw_strips(page)
            if rps is None:
                raise ValueError(f"{self._url}: page {k} is not stored raw as page 0 is (compression "
                                 f"{getattr(page.compression, 'name', page.compression)}, "
                                 f"{len(page.dataoffsets)} strips or tiles)")
            if len(self._tables) >= TABLES:
                self._tables.clear()
            self._tables[k] = (rps, np.asarray(page.dataoffsets, np.int64))
        rps, offsets = self._tables[k]
        row = nx * self._stored.itemsize
        runs: list[list[int]] = []      # [offset, bytes] of each run of rows that lie together in the file
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top = i * rps
            a, b = max(lo, top), min(hi, top + rps)
            offset, count = int(offsets[i]) + (a - top) * row, (b - a) * row
            if runs and runs[-1][0] + runs[-1][1] == offset:
                runs[-1][1] += count
            else:
                runs.append([offset, count])
        fh, parts = tif.filehandle, []
        for offset, count in runs:
            fh.seek(offset)
            data = fh.read(count)
            if len(data) != count:
                raise ValueError(f"{self._url}: page {k} rows {lo}-{hi - 1}: {len(data)} of the {count} bytes "
                                 f"at offset {offset} came; the file ends before its planes do")
            parts.append(data)
        return np.frombuffer(b"".join(parts), self._stored).reshape(hi - lo, nx).astype(self.dtype)

    def _decoded_rows(self, tif: tifffile.TiffFile, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of page k of the staged file: from the strips that hold them, each decoded by tifffile's
        decoder for the page, or from the whole page where it is not stored in such strips."""
        ny, nx = self._page_shape
        page = self._page(tif, k)
        rps = _strips(page)
        if rps is None:
            return np.asarray(page.asarray())[lo:hi].astype(self.dtype, copy=False)
        first, parts, fh = lo // rps, [], tif.filehandle
        for i in range(first, (hi - 1) // rps + 1):
            fh.seek(page.dataoffsets[i])
            data = fh.read(page.databytecounts[i])
            rows = min(rps, ny - i * rps)
            segment = page.decode(data, i)[0] if len(data) == page.databytecounts[i] else None
            if segment is None or segment.size != rows * nx:
                raise ValueError(f"{self._url}: page {k} strip {i} ({len(data)} of {page.databytecounts[i]} "
                                 f"bytes at offset {page.dataoffsets[i]}) does not decode to its {rows} rows "
                                 f"of {nx} pixels")
            parts.append(np.asarray(segment).reshape(rows, nx))
        block = np.concatenate(parts).astype(self.dtype, copy=False)
        return block[lo - first * rps:hi - first * rps]


def _close(tif: tifffile.TiffFile, fh: BinaryIO | None) -> None:
    try:
        tif.close()
    finally:
        if fh is not None:
            fh.close()


def _stated(page: tifffile.TiffPage, url: str, has: str) -> tuple[int, ...]:
    """The shape the file's shaped description states. Raises ValueError, with what the file says instead, for
    a file without one or one whose first axis is stated not to be z."""
    meta, shape = None, None
    for text in (page.description, page.description1):      # tifffile writes its own after one the user gave
        if text and text.startswith("{") and '"shape"' in text:
            try:
                meta = json.loads(text)
            except ValueError:
                meta = None
            shape = meta.get("shape") if isinstance(meta, dict) else None
        elif text and (old := OLD_SHAPE.match(text)):
            shape = [int(n) for n in old[1].replace(" ", "").split(",") if n]
        if shape is not None:
            break
    if not (isinstance(shape, list) and shape
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        said = page.description or page.description1 or ""
        raise ValueError(f"{url}: no shaped description: {NAME} takes z from the description tifffile writes "
                         f"with a stack ({{\"shape\": [z, y, x]}}), and this file's says {said[:200]!r} ({has}, "
                         f"software {page.software!r}). tiff-pages-staged-i383 reads such a file staged whole "
                         "and counts its pages; tiff-zip-member-i566 reads it by range")
    axes = meta.get("axes") if isinstance(meta, dict) else None
    if isinstance(axes, str) and len(axes) == len(shape) == 3 and axes[0].upper() not in "ZQI":
        raise ValueError(f"{url}: the shaped description states axes {axes!r} for shape {shape} ({has}): its "
                         f"pages are not z planes. {NAME} has no axis param; tiff-zip-member-i566 reads "
                         "channels and time points")
    return tuple(shape)


def _raw_strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips hold whole rows as they are (no compression, no predictor,
    full bytes, every strip of its full length), so that a row is a byte range; None for any other page."""
    ny, nx = page.shape
    itemsize = np.dtype(page.dtype).itemsize
    if (page.is_tiled or page.compression != 1 or page.predictor != 1 or page.fillorder != 1
            or page.bitspersample != itemsize * 8 or ny == 0 or nx == 0):
        return None
    rps = max(1, min(int(page.rowsperstrip), ny))
    offsets, counts = page.dataoffsets, page.databytecounts
    if len(offsets) != -(-ny // rps) or len(counts) != len(offsets):
        return None
    if any(c != (min(ny, (i + 1) * rps) - i * rps) * nx * itemsize for i, c in enumerate(counts)):
        return None
    return rps


def _strips(page: tifffile.TiffPage) -> int | None:
    """Rows per strip of a grey page whose strips can be decoded one by one, each a run of whole rows: not
    tiled, every strip present, and no JPEG (its strips need the page's tables). None for any other page, which
    is decoded whole."""
    if page.is_tiled or page.imagedepth != 1 or page.compression in JPEG:
        return None
    rps = min(int(page.rowsperstrip), page.imagelength)
    offsets, counts = page.dataoffsets, page.databytecounts
    if rps < 1 or len(offsets) != len(counts) or len(offsets) != -(-page.imagelength // rps):
        return None
    if not all(offsets) or not all(counts):
        return None
    return rps


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    return _Stack(io, src.urls[0])
