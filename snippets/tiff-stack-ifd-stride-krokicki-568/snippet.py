"""One multi-page grey TIFF at a plain HTTP(S) URL as zyx, one page per z plane, for a file of gigabytes on a
host that drops connections.

A plain multi-page TIFF chains its IFDs (one per page) through the whole file, so finding page k, or counting the
pages, by the chain costs one request per page. This snippet does not walk the chain. A file over WHOLE whose
pages are uncompressed strips is opened from three IFDs: the first, the second (the stride from one IFD to the
next: `next IFD of page 1 - IFD of page 1`) and the last, which must lie where the stride puts it and must end
the chain. `read` reads the IFD of each page it is asked for at the offset the stride gives, checks that it is
that page's IFD (same layout, pointing at the next page's), and reads the rows asked for by range. Anything that
does not fit raises; no pixel is returned from an offset no IFD gave.

A file up to WHOLE (a deflated label stack: its pages have no fixed size) is read whole into the job's block
cache and decoded by tifffile, a page at a time.

Every step that makes requests is tried again, up to ATTEMPTS times and with waits up to 30 s, when it fails in
transit.
"""
import math
import struct
import time
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

WHOLE = 64 << 20                 # a file up to this size is read whole at open ...
RUN = 8 << 20                    # ... in range requests of this size
WAITS = (1, 2, 4, 8, 16, 30, 30, 30, 30, 30, 30)    # seconds before each further attempt of a step
ATTEMPTS = len(WAITS) + 1        # tries per step that makes requests
PATIENCE = 600.0                 # seconds after which a step that still fails is not tried again
STACK_AXES = ("YX", "ZYX", "IYX", "QYX")    # tifffile's axes of a grey page or a stack of them
MAX_TAGS = 4096                  # more entries than this is not an IFD
MAX_STRIPS = 1 << 20             # nor has a tag read here more values than this
# TIFF tags this snippet reads; the others of an IFD are skipped
WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER = 256, 257, 258, 259, 262, 266
STRIP_OFFSETS, SAMPLES, STRIP_COUNTS, PREDICTOR, TILE_WIDTH, FORMAT = 273, 277, 279, 317, 322, 339
WANTED = (WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, STRIP_OFFSETS, SAMPLES, STRIP_COUNTS,
          PREDICTOR, TILE_WIDTH, FORMAT)
INTEGERS = {1: "B", 3: "H", 4: "I", 16: "Q"}      # TIFF field type -> struct code: BYTE, SHORT, LONG, LONG8
KINDS = {1: "u", 2: "i", 3: "f"}                  # SampleFormat -> numpy kind
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a refused or dropped connection, a
    proxy's 502 to a CONNECT, a timeout, a body cut short), a 5xx answer, and the harness's plain OSError for a
    body of the wrong length. Told by class name, since a snippet may not import the client. A 429 is not one:
    the harness has already waited as long as the server named."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and status >= 500
    return type(e) is OSError and e.errno is None


def _patient(step: Callable[[], T]) -> T:
    """`step()`, tried up to ATTEMPTS times within PATIENCE while it fails in transit, WAITS apart; any other
    error (BudgetExceeded, HostNotAllowed, NeedsFetch, a 404, this snippet's own) is raised at once."""
    start = time.monotonic()
    for attempt in range(ATTEMPTS):
        try:
            return step()
        except Exception as e:
            if attempt == ATTEMPTS - 1 or not _transient(e) or time.monotonic() - start > PATIENCE:
                raise
            time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


class _File:
    """The file's bytes by position, each read tried patiently."""

    def __init__(self, io: IO, url: str):
        self.url = url
        try:
            self._take(_patient(lambda: io.open(url)), True)
        except NeedsFetch:      # a server without Range (it says so at open, or at the first read): staged whole
            self._take(open(_patient(lambda: io.fetch(url)), "rb"), False)

    def _take(self, fh: BinaryIO, ranged: bool) -> None:
        self.fh, self.ranged = fh, ranged       # ranged: reads are range requests, kept in the job's block cache
        self.size = fh.seek(0, 2)
        self.head = self.at(0, min(16, self.size))

    def at(self, pos: int, n: int) -> bytes:
        if pos < 0 or n < 0 or pos + n > self.size:
            raise ValueError(f"{self.url}: bytes {pos}..{pos + n} lie outside the file ({self.size} B)")
        fh = self.fh
        data = _patient(lambda: (fh.seek(pos), fh.read(n))[1])
        if len(data) != n:
            raise ValueError(f"{self.url}: {len(data)} of {n} bytes read at {pos}")
        return data


class _Ifd:
    """One IFD, read at an offset that is known and not found by walking: the tags of WANTED and the offset of
    the next IFD. Raises ValueError when the bytes there are not an IFD."""

    def __init__(self, f: _File, offset: int, order: str, big: bool):
        count_code, entry_code, word = ("Q", "HHQ8s", "Q") if big else ("H", "HHI4s", "I")
        entry_size, word_size = struct.calcsize(order + entry_code), struct.calcsize(order + word)
        self.offset = offset
        try:
            (n,) = struct.unpack(order + count_code, f.at(offset, struct.calcsize(order + count_code)))
            if not 1 <= n <= MAX_TAGS:
                raise ValueError(f"{n} entries")
            raw = f.at(offset + struct.calcsize(order + count_code), n * entry_size + word_size)
            self.tags: dict[int, tuple[int, ...]] = {}
            last = -1
            for i in range(n):
                code, kind, count, value = struct.unpack(order + entry_code, raw[i * entry_size:(i + 1) * entry_size])
                if code <= last:
                    raise ValueError(f"tag {code} after tag {last}")
                last = code
                if code not in WANTED:
                    continue
                if kind not in INTEGERS or not 1 <= count <= MAX_STRIPS:
                    raise ValueError(f"tag {code} has field type {kind}, count {count}")
                fmt = f"{order}{count}{INTEGERS[kind]}"
                if struct.calcsize(fmt) > word_size:        # the values lie elsewhere; the entry holds where
                    value = f.at(struct.unpack(order + word, value)[0], struct.calcsize(fmt))
                self.tags[code] = struct.unpack(fmt, value[:struct.calcsize(fmt)])
            (self.next,) = struct.unpack(order + word, raw[-word_size:])
        except (ValueError, struct.error) as e:
            reason = str(e).removeprefix(f"{f.url}: ")
            raise ValueError(f"{f.url}: no IFD at byte {offset} ({reason})") from None

    def one(self, code: int, default: int) -> int:
        return self.tags.get(code, (default,))[0]

    def layout(self) -> tuple[int, ...]:
        """What every page of a stack must share with the first."""
        return (self.one(WIDTH, 0), self.one(LENGTH, 0), self.one(BITS, 1), self.one(FORMAT, 1),
                self.one(SAMPLES, 1), self.one(COMPRESSION, 1), self.one(PHOTOMETRIC, 1),
                self.one(FILL_ORDER, 1), self.one(PREDICTOR, 1), int(TILE_WIDTH in self.tags))

    def run(self, nbytes: int) -> int | None:
        """File offset of the page's pixels when its strips are one run of `nbytes` in row order, else None."""
        offsets, counts = self.tags.get(STRIP_OFFSETS, ()), self.tags.get(STRIP_COUNTS, ())
        if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
            return None
        if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
            return None
        return offsets[0]


class _Strided:
    """A stack over WHOLE, pages of uncompressed strips: IFDs at a constant stride, rows read by range."""

    access = "chunk"
    voxel_size_nm = None        # plain TIFF resolution tags describe print size, not pixels

    def __init__(self, f: _File, count: int | None):
        self._f, url = f, f.url
        if f.head[:2] not in (b"II", b"MM"):
            raise ValueError(f"{url}: not a TIFF (first bytes {f.head[:4]!r})")
        self._order = "<" if f.head[:2] == b"II" else ">"
        version = struct.unpack(self._order + "H", f.head[2:4])[0]
        if version not in (42, 43) or (version == 43 and f.head[4:8] != struct.pack(self._order + "HH", 8, 0)):
            raise ValueError(f"{url}: not a TIFF (first bytes {f.head[:8]!r})")
        self._big = version == 43
        first = struct.unpack(self._order + ("Q" if self._big else "I"), f.head[8:16] if self._big else f.head[4:8])[0]
        page0 = self._ifd(first)
        self._layout = page0.layout()
        nx, ny, bits, fmt, samples, compression, photometric, fill, predictor, tiled = self._layout
        whole = f"a stack over {WHOLE >> 20} MiB is read by row ranges, which takes pages of uncompressed strips"
        if tiled:
            raise ValueError(f"{url}: the pages are tiled; {whole} (tiff-tiled-http reads tiles by range)")
        if compression != 1 or predictor != 1 or fill != 1:
            raise ValueError(f"{url}: {f.size} B, pages stored with TIFF compression {compression}, predictor "
                             f"{predictor}, fill order {fill}; {whole}: compressed pages have no fixed size")
        if samples != 1 or photometric not in (0, 1):
            raise ValueError(f"{url}: {samples} samples per pixel, photometric {photometric}; this snippet reads "
                             "grey pages (1 sample, photometric 0 or 1)")
        if fmt not in KINDS or bits not in (8, 16, 32, 64) or (fmt == 3 and bits == 8) or nx < 1 or ny < 1:
            raise ValueError(f"{url}: {nx}x{ny} pages of {bits}-bit samples of TIFF sample format {fmt}; this "
                             "snippet reads 8, 16, 32 and 64-bit integers and 16, 32 and 64-bit floats")
        self._stored = np.dtype(f"{self._order}{KINDS[fmt]}{bits // 8}")
        self.dtype = self._stored.newbyteorder("=")
        self._page_bytes = ny * nx * self._stored.itemsize
        self._data: dict[int, int] = {}         # page -> offset of its pixels, for each page whose IFD was checked
        # the IFDs: page 0's where the header says, page k's (k >= 1) at _second + (k - 1) * _stride
        self._first, self._second, self._stride = first, page0.next, 0
        pages = [page0]         # the first two, as the chain gives them
        if page0.next:
            pages.append(self._ifd(page0.next))
        if pages[-1].next == 0:
            nz = len(pages)
            fits = f"the file has {nz} page(s)"
        else:
            self._stride = pages[1].next - pages[1].offset
            if self._stride <= 0:
                raise ValueError(f"{url}: the IFD of page 1 is at byte {pages[1].offset} and that of page 2 at "
                                 f"{pages[1].next}; this snippet reads a stack whose IFDs follow each other")
            nz = max(3, 1 + math.ceil((f.size - pages[1].offset) / self._stride))     # as many as fit the file
            fits = (f"the file is {f.size} B and its IFDs are {self._stride} B apart from byte {self._second} "
                    f"on, which fits {nz} pages")
        if count is not None and min(count, 3) != min(nz, 3):       # the chain says 1, 2 or more
            raise ValueError(f"{url}: params.count says {count} page(s); {fits}")
        self._nz = nz = nz if count is None else count
        try:
            for k, ifd in enumerate(pages):
                self._check(k, ifd)
            self._offset(nz - 1)        # the last page's IFD lies where the stride puts it and ends the chain
        except ValueError as e:
            raise ValueError(f"{e}; {fits}" + ("" if count is None else f", params.count says {count}")) from None
        self.shape: tuple[int, ...] = (nz, ny, nx) if nz > 1 else (ny, nx)
        self.axes = "zyx" if nz > 1 else "yx"

    def _ifd(self, offset: int) -> _Ifd:
        return _Ifd(self._f, offset, self._order, self._big)

    def _ifd_at(self, k: int) -> int:
        return self._first if k == 0 else self._second + (k - 1) * self._stride

    def _offset(self, k: int) -> int:
        """Offset of page k's pixels, from its own IFD; the IFD is read and checked the first time."""
        if k not in self._data:
            self._check(k, self._ifd(self._ifd_at(k)))
        return self._data[k]

    def _check(self, k: int, ifd: _Ifd) -> None:
        """The IFD at page k's place is page k's: the first page's layout, strips in one run, and the next IFD
        where page k + 1's is (none after the last page)."""
        url = self._f.url
        if ifd.layout() != self._layout:
            raise ValueError(f"{url}: the IFD at byte {ifd.offset}, where page {k}'s is by the stride, describes "
                             f"another page than the first (width, length, bits, sample format, samples, "
                             f"compression, photometric, fill order, predictor, tiled: {ifd.layout()} against "
                             f"{self._layout})")
        expected = 0 if k == self._nz - 1 else self._ifd_at(k + 1)
        if ifd.next != expected:
            raise ValueError(f"{url}: the IFD of page {k} (of {self._nz}, from 0) at byte {ifd.offset} names "
                             + (f"byte {ifd.next}" if ifd.next else "no IFD") + " as the next, not "
                             + (f"byte {expected}" if expected else "the end of the chain")
                             + "; the IFDs are not at a constant stride, or the page count is another")
        run = ifd.run(self._page_bytes)
        if run is None or run + self._page_bytes > self._f.size:
            raise ValueError(f"{url}: the strips of page {k} (IFD at byte {ifd.offset}) are not one run of "
                             f"{self._page_bytes} B in row order inside the file; rows cannot be read by range")
        self._data[k] = run

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            planes = [self._plane(k, y, x) for k in range(self._nz)[sel]]
            return np.stack(planes) if planes else np.empty((0, *self.shape[-2:]), self.dtype)[:, y, x]
        return self._plane(range(self._nz)[sel], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Rows y of page k, read as one byte range, then columns x of them."""
        ny, nx = self.shape[-2:]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row_bytes = nx * self._stored.itemsize
        buf = self._f.at(self._offset(k) + lo * row_bytes, (hi - lo) * row_bytes)
        block = np.frombuffer(buf, self._stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]


class _Whole:
    """A stack up to WHOLE: read whole into the job's block cache, its pages decoded by tifffile."""

    access = "plane"            # a page is decoded whole
    voxel_size_nm = None        # plain TIFF resolution tags describe print size, not pixels

    def __init__(self, f: _File, count: int | None):
        if f.ranged:            # tifffile visits every IFD: all of the file, in a few large requests
            for pos in range(0, f.size, RUN):
                f.at(pos, min(RUN, f.size - pos))
        f.fh.seek(0)
        self._tif = tifffile.TiffFile(f.fh)
        s = self._tif.series[0]
        nz = s.shape[0] if len(s.shape) == 3 else 1
        if len(self._tif.series) != 1 or s.axes not in STACK_AXES or len(self._tif.pages) != nz:
            raise ValueError(f"{f.url}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(self._tif.pages)} pages "
                             f"in {len(self._tif.series)} series; this snippet reads one multi-page grey stack "
                             "with one page per z plane")
        if count is not None and nz != count:
            raise ValueError(f"{f.url}: params.count says {count} pages; the file has {nz}")
        self._nz, self._page_shape = nz, tuple(s.shape[-2:])
        self.shape: tuple[int, ...] = tuple(s.shape) if nz > 1 else self._page_shape
        self.axes = "zyx" if nz > 1 else "yx"
        self.dtype = np.dtype(s.dtype).newbyteorder("=")

    def __del__(self) -> None:          # the harness never closes arrays; the file's handle goes with this one
        if getattr(self, "_tif", None) is not None:
            self._tif.close()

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
        tif = self._tif         # its bytes are in the block cache; a block that is not is asked for patiently
        return _patient(lambda: np.asarray(tif.pages[k].asarray()).astype(self.dtype, copy=False)[y, x])


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1]:
        raise ValueError(f"tiff-stack-ifd-stride-krokicki-568 reads one TIFF at one plain url, got {list(src.urls)}")
    f = _File(io, src.urls[0])
    return _Whole(f, count) if f.size <= WHOLE else _Strided(f, count)
