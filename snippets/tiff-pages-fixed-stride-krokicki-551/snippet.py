"""One uncompressed multi-page grey TIFF at a plain URL, one page per z plane, as zyx, read without visiting
the page directories between the first and the last.

A TIFF's pages are a linked list: each page directory (IFD) points at the next. A writer that appends page after
page (libtiff, and MATLAB and MIB through it) puts every directory behind its page's pixels, so listing the pages
of a 2.4 GB stack touches one 1 MiB block per page: about 1 GB over a host that drops connections. Such a file is
regular, though: when every page has the same size and the same tags, page k's pixels and directory lie exactly
k strides behind page 0's. This snippet reads the header and the first directory, takes the stride from the first
directory's pointer to the second, derives the page count from the file size, and checks the last directory at
the offset the stride predicts. A row range of a plane is then one range read at a computed offset. A file that
is not laid out so is refused at open.

Every step that makes requests is tried again when it fails in transit (a timeout, a dropped connection, a proxy
error such as 502 Bad Gateway, a 5xx answer), on top of the harness's own retries of one request.
"""
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ATTEMPTS = 6                # tries per step that makes requests ...
WAIT = 5.0                  # ... this many seconds apart at first, then doubled: 5, 10, 20, 40, 80
MAX_TAGS = 4096             # more entries than this is no page directory
MAX_VALUES = 16 << 20       # bytes of one tag's values (the strip offsets of a tall page)

WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER = 256, 257, 258, 259, 262, 266
STRIP_OFFSETS, SAMPLES, ROWS_PER_STRIP, STRIP_COUNTS = 273, 277, 278, 279
PREDICTOR, TILE_WIDTH, TILE_OFFSETS, SAMPLE_FORMAT = 317, 322, 324, 339
READ = (WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, STRIP_OFFSETS, SAMPLES, ROWS_PER_STRIP,
        STRIP_COUNTS, PREDICTOR, SAMPLE_FORMAT)
INTS = {1: "B", 3: "H", 4: "I", 16: "Q"}        # BYTE, SHORT, LONG, LONG8: the types of the tags read here
DEFAULTS = {BITS: 1, COMPRESSION: 1, FILL_ORDER: 1, SAMPLES: 1, PREDICTOR: 1, SAMPLE_FORMAT: 1}
KINDS = {1: "u", 2: "i", 3: "f"}                # SampleFormat -> numpy kind
COMPRESSIONS = {1: "none", 5: "lzw", 7: "jpeg", 8: "deflate", 32773: "packbits", 32946: "deflate", 50000: "zstd"}
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 to the tunnel), 5xx/429 answers, and the harness's own error for
    a body shorter than promised (a bare OSError). Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status == 429)
    return type(e) is OSError and e.errno is None


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried up to ATTEMPTS times while it fails in transit; any other error is raised at once."""
    for attempt in range(ATTEMPTS):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, a 404, ValueError: not transient
            if attempt == ATTEMPTS - 1 or not _transient(e):
                raise
            time.sleep(WAIT * 2 ** attempt)
    raise AssertionError("unreachable")


def _at(fh: BinaryIO, pos: int, n: int) -> bytes:
    fh.seek(pos)
    data = fh.read(n)
    if len(data) != n:
        raise ValueError(f"the file gave {len(data)} of the {n} bytes at offset {pos}")
    return data


@dataclass(frozen=True)
class _Directory:
    """One page directory: the values of the tags this snippet reads, which tags there are, and the offset of
    the next directory (0 in the last)."""
    offset: int
    nbytes: int                         # the entry count, the entries and the next pointer
    values: dict[int, tuple[int, ...]]
    present: frozenset[int]
    next: int

    def one(self, tag: int) -> int | None:
        v = self.values.get(tag, (DEFAULTS[tag],) if tag in DEFAULTS else ())
        return v[0] if len(v) == 1 else None


def _directory(fh: BinaryIO, order: str, big: bool, offset: int, size: int) -> _Directory:
    """The directory at `offset` of a classic TIFF or a BigTIFF. ValueError when there is none."""
    n_code, word = ("Q", 8) if big else ("H", 4)        # entry count; a count, value or offset field
    w_code = "Q" if big else "I"
    entry, lead = 4 + 2 * word, struct.calcsize(n_code)
    if not 0 < offset <= size - lead - entry - word:
        raise ValueError(f"offset {offset} leaves no room for a directory in {size} bytes")
    n, = struct.unpack(order + n_code, _at(fh, offset, lead))
    if not 0 < n <= MAX_TAGS or offset + lead + n * entry + word > size:
        raise ValueError(f"{n} entries at offset {offset}: not a page directory")
    body = _at(fh, offset + lead, n * entry + word)
    values: dict[int, tuple[int, ...]] = {}
    present = set()
    for i in range(n):
        tag, kind, count = struct.unpack_from(f"{order}HH{w_code}", body, i * entry)
        present.add(tag)
        if tag not in READ:
            continue
        if kind not in INTS or not 0 < count * struct.calcsize(INTS[kind]) <= MAX_VALUES:
            raise ValueError(f"tag {tag} at offset {offset} has type {kind} and count {count}: not a page directory")
        nbytes = count * struct.calcsize(INTS[kind])
        if nbytes <= word:
            raw = body[i * entry + 4 + word:i * entry + 4 + word + nbytes]
        else:
            where, = struct.unpack_from(order + w_code, body, i * entry + 4 + word)
            if where + nbytes > size:
                raise ValueError(f"tag {tag} at offset {offset} points past the end of the file")
            raw = _at(fh, where, nbytes)
        values[tag] = struct.unpack(f"{order}{count}{INTS[kind]}", raw)
    nxt, = struct.unpack_from(order + w_code, body, n * entry)
    return _Directory(offset, lead + len(body), values, frozenset(present), nxt)


def _grey_page(d: _Directory, order: str) -> tuple[int, int, np.dtype, int]:
    """(rows, columns, stored dtype, offset of the first pixel) of a page this snippet can read by range: grey,
    uncompressed, in strips that follow each other. ValueError says what the page is instead."""
    ny, nx = d.one(LENGTH), d.one(WIDTH)
    if not ny or not nx:
        raise ValueError("the first directory gives no ImageWidth and ImageLength")
    if TILE_WIDTH in d.present or TILE_OFFSETS in d.present:
        raise ValueError("the pages are tiled; this snippet reads pages stored in strips")
    compression = d.one(COMPRESSION)
    if compression != 1:
        raise ValueError(f"compression {compression} ({COMPRESSIONS.get(compression, 'unknown')}); this snippet "
                         "reads uncompressed pages only (compression 1), by computed offsets")
    samples, photometric = d.one(SAMPLES), d.one(PHOTOMETRIC)
    if samples != 1 or photometric not in (0, 1):
        raise ValueError(f"{samples} sample(s) per pixel, photometric {photometric}; this snippet reads grey "
                         "pages (1 sample, photometric 0 or 1)")
    if d.one(FILL_ORDER) != 1 or d.one(PREDICTOR) != 1:
        raise ValueError(f"fill order {d.one(FILL_ORDER)}, predictor {d.one(PREDICTOR)}; this snippet reads "
                         "stored samples as they are (both 1)")
    bits, kind = d.one(BITS), KINDS.get(d.one(SAMPLE_FORMAT))
    if kind is None or bits not in ((16, 32, 64) if kind == "f" else (8, 16, 32, 64)):
        raise ValueError(f"{bits} bits per sample, sample format {d.one(SAMPLE_FORMAT)}; this snippet reads "
                         "8, 16, 32 and 64 bit integers and 16, 32 and 64 bit floats")
    stored = np.dtype(f"{order}{kind}{bits // 8}")
    offsets, counts = d.values.get(STRIP_OFFSETS, ()), d.values.get(STRIP_COUNTS, ())
    if not offsets or len(offsets) != len(counts):
        raise ValueError(f"{len(offsets)} strip offsets and {len(counts)} strip byte counts")
    if sum(counts) != ny * nx * stored.itemsize:
        raise ValueError(f"the strips hold {sum(counts)} bytes, {ny} x {nx} {stored.name} pixels are "
                         f"{ny * nx * stored.itemsize}")
    if any(o + c != following for o, c, following in zip(offsets, counts, offsets[1:])):
        raise ValueError("the strips of a page do not follow each other in the file")
    return ny, nx, stored, offsets[0]


class _Stack:
    def __init__(self, io: IO, url: str, count: int | None):
        self._io, self._url = io, url
        self._whole: Path | None = None     # the staged file, for a server that does not answer Range
        nz, ny, nx, self._stored, self._data, self._stride = self._with_file(lambda fh: self._layout(fh, count))
        self._page = (ny, nx)
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (nz, ny, nx)
        self.dtype = self._stored.newbyteorder("=")
        self.voxel_size_nm = None       # see the README: the resolution tags are per inch, the z step has no unit
        self.access = "chunk" if self._whole is None else "file"

    def _with_file(self, step: Callable[[BinaryIO], T]) -> T:
        """`step` on the open file, retried in transit; a server that will not serve ranges gets the file staged."""
        def attempt() -> T:
            if self._whole is None:
                try:
                    with self._io.open(self._url) as fh:
                        return step(fh)
                except NeedsFetch:
                    self._whole = self._io.fetch(self._url)
            with open(self._whole, "rb") as fh:
                return step(fh)
        return _retry(attempt)

    def _layout(self, fh: BinaryIO, count: int | None) -> tuple[int, int, int, np.dtype, int, int]:
        """(pages, rows, columns, stored dtype, offset of page 0's pixels, stride) of a regular file."""
        url, size = self._url, fh.seek(0, 2)
        head = _at(fh, 0, min(16, size))
        order = {b"II": "<", b"MM": ">"}.get(head[:2])
        magic = struct.unpack(order + "H", head[2:4])[0] if order and len(head) >= 8 else None
        if magic == 42:
            big, first_at = False, struct.unpack(order + "I", head[4:8])[0]
        elif magic == 43 and len(head) == 16 and struct.unpack(order + "HH", head[4:8]) == (8, 0):
            big, first_at = True, struct.unpack(order + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{url}: not a TIFF: its first bytes are {head[:8]!r}")
        try:
            first = _directory(fh, order, big, first_at, size)
            ny, nx, stored, data = _grey_page(first, order)
        except ValueError as e:
            raise ValueError(f"{url}: {e}") from None
        nbytes = ny * nx * stored.itemsize
        where = f"first directory at {first_at} ({first.nbytes} bytes), its pixels at {data} ({nbytes} bytes)"
        if first.next == 0:
            raise ValueError(f"{url}: one page directory only ({where}, {size} bytes in the file); this snippet "
                             "reads a stack of several pages")
        stride, start = first.next - first_at, min(first_at, data)
        # one record = one page's pixels and its directory, in either order, without overlap
        if stride < nbytes + first.nbytes or max(first_at + first.nbytes, data + nbytes) > start + stride or not (
                first_at + first.nbytes <= data or data + nbytes <= first_at):
            raise ValueError(f"{url}: the second directory at {first.next} is not one page behind the first "
                             f"({where}). {_IRREGULAR}")
        nz, rest = divmod(size - start, stride)
        if rest or nz < 2:
            raise ValueError(f"{url}: the file's {size} bytes are not {start} + a whole number of pages of "
                             f"{stride} bytes ({where}, second directory at {first.next}). {_IRREGULAR}")
        last_at = first_at + (nz - 1) * stride
        try:
            last = _directory(fh, order, big, last_at, size)
        except ValueError as e:
            raise ValueError(f"{url}: no directory at {last_at}, where the stride of {stride} bytes puts that of "
                             f"the last of {nz} pages: {e}. {_IRREGULAR}") from None
        shift = (nz - 1) * stride
        same = {t: v for t, v in first.values.items() if t != STRIP_OFFSETS}
        if (last.next != 0 or last.present != first.present or last.values.get(STRIP_OFFSETS) != tuple(
                o + shift for o in first.values[STRIP_OFFSETS])
                or {t: v for t, v in last.values.items() if t != STRIP_OFFSETS} != same):
            raise ValueError(f"{url}: the directory at {last_at}, where the stride of {stride} bytes puts that of "
                             f"the last of {nz} pages, is not the last page's: next directory {last.next} "
                             f"(expected 0), {last.one(LENGTH)} x {last.one(WIDTH)} pixels (first page {ny} x {nx}), "
                             f"first strip at {(last.values.get(STRIP_OFFSETS) or (None,))[0]} (expected "
                             f"{data + shift}). "
                             f"{_IRREGULAR}")
        if count is not None and nz != count:
            raise ValueError(f"{url} has {nz} pages of {ny} x {nx} {stored.name} ({size} bytes = {start} + {nz} "
                             f"x {stride}, last directory found at {last_at}); params.count says {count}")
        return nz, ny, nx, stored, data, stride

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nz, ny, nx = self.shape
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k, y, x) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        return self._plane(range(nz)[z], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Rows y and columns x of page k: the bytes of the first to the last row asked for, in one read."""
        ny, nx = self._page
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((0, nx), self.dtype)[:, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        row = nx * self._stored.itemsize
        start, length = self._data + k * self._stride + lo * row, (hi - lo) * row
        try:
            buf = self._with_file(lambda fh: _at(fh, start, length))
        except ValueError as e:
            raise ValueError(f"{self._url}: page {k}, rows {lo}-{hi - 1}: {e}") from None
        block = np.frombuffer(buf, self._stored).reshape(hi - lo, nx)
        if not isinstance(y, slice):
            return block[0, x].astype(self.dtype)
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x].astype(self.dtype)


_IRREGULAR = ("This snippet reads a file whose pages and directories repeat at one stride, and never visits the "
              "directories in between; tiff-series-glob reads any multi-page grey TIFF by visiting them all.")


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 2):
        raise ValueError(f"params.count must be an integer of 2 or more (the file's page count), got {count!r}")
    if len(src.urls) != 1:
        raise ValueError(f"tiff-pages-fixed-stride-krokicki-551 reads one multi-page file, got {len(src.urls)} urls")
    return _Stack(io, src.urls[0], count)
