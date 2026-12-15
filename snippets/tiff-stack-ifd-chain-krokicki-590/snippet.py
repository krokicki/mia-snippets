"""One multi-page grey TIFF at a plain HTTP(S) URL as zyx, one page per z plane, whose page directories (IFDs)
are followed only as far as a read needs them.

A TIFF's IFDs are a chain: each names the next, and nothing in the file says where page k's is. Open reads the
first IFD alone. The number of pages is what the file states about itself (tifffile's `{"shape": [...]}` in the
first page's description); a file that states none has its chain walked at open to count them. `read` walks the
chain from the last IFD it knows to the page it is asked for, remembers every IFD on the way, and then reads the
strips that hold the rows asked for and nothing else of the page: a byte range of rows where the page is
uncompressed, whole strips to inflate where it is compressed.

So the cost of a read follows the file's layout, whichever it is:
- pixels in one block and the IFDs of pages 1.. behind it (tifffile writing one array): the walk stays in the
  file's tail;
- an IFD in front of every compressed page (tifffile writing a compressed array): the walk passes the pages in
  front of the one asked for, which it takes in long runs, several requests at once;
- an IFD between uncompressed pages longer than 1 MiB: one small request per page passed.

Every step that makes requests is tried again, up to ATTEMPTS times and with waits up to 30 s, when it fails in
transit.
"""
import json
import struct
import time
import zlib
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-stack-ifd-chain-krokicki-590"
BLOCK = 1 << 20                  # io reads in blocks of this size; IFDs nearer to each other are read in runs
PEEK = 64 << 10                  # bytes taken at an IFD that is read on its own (io makes a block of it)
RUN = 32 << 20                   # the longest run of the file taken in one read while walking (io: 8 MiB a request)
WAITS = (1, 2, 4, 8, 16, 30, 30, 30, 30, 30, 30)    # seconds before each further attempt of a step
ATTEMPTS = len(WAITS) + 1        # tries per step that makes requests
PATIENCE = 600.0                 # seconds after which a step that still fails is not tried again
MAX_TAGS = 4096                  # more entries than this is not an IFD
MAX_VALUES = 1 << 24             # nor has a tag read here more values than this
MAX_TEXT = 1 << 20               # a longer description is not looked at
STACK_AXES = ("YX", "ZYX", "IYX", "QYX")    # tifffile's axes of a grey page or a stack of them
# TIFF tags this snippet reads; the others of an IFD are skipped
SUBFILE, WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION = 254, 256, 257, 258, 259, 262, 266, 270
STRIP_OFFSETS, ORIENTATION, SAMPLES, ROWS_PER_STRIP, STRIP_COUNTS = 273, 274, 277, 278, 279
PREDICTOR, TILE_WIDTH, FORMAT = 317, 322, 339
NUMBERS = (SUBFILE, WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, STRIP_OFFSETS, ORIENTATION, SAMPLES,
           ROWS_PER_STRIP, STRIP_COUNTS, PREDICTOR, TILE_WIDTH, FORMAT)
INTEGERS = {1: "u1", 3: "u2", 4: "u4", 16: "u8"}      # TIFF field type -> numpy code: BYTE, SHORT, LONG, LONG8
KINDS = {1: "u", 2: "i", 3: "f"}                      # SampleFormat -> numpy kind
T = TypeVar("T")


def _lzw(data: bytes) -> bytes:
    return imagecodecs.lzw_decode(data)


def _zstd(data: bytes) -> bytes:
    return imagecodecs.zstd_decode(data)


def _packbits(data: bytes) -> bytes:
    return imagecodecs.packbits_decode(data)


# TIFF compression -> (its name, how one strip is decoded); 1 is read by row ranges
CODECS: dict[int, tuple[str, Callable[[bytes], bytes]]] = {
    8: ("deflate", zlib.decompress), 32946: ("deflate", zlib.decompress), 5: ("lzw", _lzw),
    50000: ("zstd", _zstd), 32773: ("packbits", _packbits)}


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
    """The file's bytes by position, each read tried patiently. `hold` keeps one run of them in memory, from
    which `at` answers while a walk parses the IFDs inside it."""

    def __init__(self, io: IO, url: str):
        self.url = url
        self._held: tuple[int, bytes] = (0, b"")
        try:
            self._take(_patient(lambda: io.open(url)), True)
        except NeedsFetch:      # a server without Range (it says so at open, or at the first read): staged whole
            self._take(open(_patient(lambda: io.fetch(url)), "rb"), False)

    def _take(self, fh: BinaryIO, ranged: bool) -> None:
        self.fh, self.ranged = fh, ranged       # ranged: reads are range requests, kept in the job's block cache
        self.size = fh.seek(0, 2)
        self.head = self.at(0, min(16, self.size))

    def _read(self, pos: int, n: int) -> bytes:
        if pos < 0 or n < 0 or pos + n > self.size:
            raise ValueError(f"{self.url}: bytes {pos}..{pos + n} lie outside the file ({self.size} B)")
        fh = self.fh
        data = _patient(lambda: (fh.seek(pos), fh.read(n))[1])
        if len(data) != n:
            raise ValueError(f"{self.url}: {len(data)} of {n} bytes read at {pos}")
        return data

    def at(self, pos: int, n: int) -> bytes:
        start, held = self._held
        if start <= pos and pos + n <= start + len(held):
            return held[pos - start:pos - start + n]
        return self._read(pos, n)

    def holds(self, pos: int) -> bool:
        start, held = self._held
        return start <= pos < start + len(held)

    def hold(self, pos: int, n: int) -> None:
        """Keep the bytes from `pos` on, `n` of them or as many as the file has."""
        if not 0 <= pos < self.size:
            raise ValueError(f"{self.url}: byte {pos} lies outside the file ({self.size} B)")
        self._held = (pos, self._read(pos, min(n, self.size - pos)))

    def drop(self) -> None:
        self._held = (0, b"")


class _Ifd:
    """One IFD at the offset the header or the IFD before it names: the tags of NUMBERS, the first page's
    description, and the offset of the next IFD. Raises ValueError when the bytes there are not an IFD."""

    def __init__(self, f: _File, offset: int, order: str, big: bool, text: bool = False):
        count_code, entry_code, word = ("Q", "HHQ8s", "Q") if big else ("H", "HHI4s", "I")
        entry_size, word_size = struct.calcsize(order + entry_code), struct.calcsize(order + word)
        self.offset, self.text = offset, ""
        self.tags: dict[int, np.ndarray] = {}
        try:
            (n,) = struct.unpack(order + count_code, f.at(offset, struct.calcsize(order + count_code)))
            if not 1 <= n <= MAX_TAGS:
                raise ValueError(f"{n} entries")
            raw = f.at(offset + struct.calcsize(order + count_code), n * entry_size + word_size)
            last = -1
            for i in range(n):
                code, kind, count, value = struct.unpack(order + entry_code, raw[i * entry_size:(i + 1) * entry_size])
                if code <= last:
                    raise ValueError(f"tag {code} after tag {last}")
                last = code
                if code == DESCRIPTION and text and kind == 2 and count <= MAX_TEXT:
                    if count > word_size:
                        value = f.at(struct.unpack(order + word, value)[0], count)
                    self.text = value[:count].split(b"\0", 1)[0].decode("utf-8", "replace")
                if code not in NUMBERS:
                    continue
                if kind not in INTEGERS or not 1 <= count <= MAX_VALUES:
                    raise ValueError(f"tag {code} has field type {kind}, count {count}")
                dtype = np.dtype(order + INTEGERS[kind])
                if count * dtype.itemsize > word_size:      # the values lie elsewhere; the entry holds where
                    value = f.at(struct.unpack(order + word, value)[0], count * dtype.itemsize)
                self.tags[code] = np.frombuffer(value, dtype, count).astype(np.int64)
            (self.next,) = struct.unpack(order + word, raw[-word_size:])
        except (ValueError, struct.error) as e:
            reason = str(e).removeprefix(f"{f.url}: ")
            raise ValueError(f"{f.url}: no IFD at byte {offset} ({reason})") from None

    def one(self, code: int, default: int) -> int:
        return int(self.tags[code][0]) if code in self.tags else default

    def layout(self) -> tuple[int, ...]:
        """What every page of a stack must share with the first."""
        return (self.one(WIDTH, 0), self.one(LENGTH, 0), self.one(BITS, 1), self.one(FORMAT, 1),
                self.one(SAMPLES, 1), self.one(COMPRESSION, 1), self.one(PHOTOMETRIC, 1), self.one(FILL_ORDER, 1),
                self.one(PREDICTOR, 1), int(TILE_WIDTH in self.tags), self.one(ORIENTATION, 1),
                self.one(SUBFILE, 0) & 1, min(self.one(ROWS_PER_STRIP, 1 << 62), max(self.one(LENGTH, 0), 1)))


def _stated(text: str, ny: int, nx: int, url: str) -> int | None:
    """The number of pages the first page's description states: tifffile's `{"shape": [z, y, x]}`, or ImageJ's
    `images=`. None when it states none. Raises when it states a stack whose pages are not its z planes."""
    others = ("Samples, channels and time points are read by tiff-zip-member-channel, tiff-zip-member-timepoint "
              "and tiff-zip-member-krokicki-577")
    if text.lstrip().startswith(("<?xml", "<OME")):
        raise ValueError(f"{url}: the first page's description is XML (an OME-TIFF), which names the axes of the "
                         f"pages; {NAME} does not read it and takes pages as z planes only. {others}")
    if text.startswith("ImageJ="):
        info = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        n = {key: int(info[key]) if info.get(key, "").isdigit() else 1 for key in ("images", "channels", "frames")}
        if n["channels"] > 1 or n["frames"] > 1:
            raise ValueError(f"{url}: an ImageJ hyperstack of {n['images']} images in {n['channels']} channel(s) "
                             f"and {n['frames']} frame(s); {NAME} reads a stack whose pages are its z planes. "
                             f"{others}")
        return n["images"] if info.get("images", "").isdigit() and n["images"] > 0 else None
    try:
        meta = json.loads(text) if text.lstrip().startswith("{") else None
    except (ValueError, RecursionError):
        meta = None
    shape = meta.get("shape") if isinstance(meta, dict) else None
    if not isinstance(shape, list) or not shape or not all(type(n) is int and n > 0 for n in shape):
        return None
    axes = meta.get("axes")
    lead = [n for n in shape[:-2] if n != 1]
    named = "".join(a for a, n in zip(axes, shape) if n != 1 or a in "YX") if isinstance(axes, str) and len(
        axes) == len(shape) else None
    if shape[-2:] != [ny, nx] or len(lead) > 1 or (named is not None and named not in STACK_AXES):
        raise ValueError(f"{url}: the first page is {ny} x {nx} and its description states shape {shape}"
                         + (f", axes {axes!r}" if isinstance(axes, str) else "") + f"; {NAME} reads a stack "
                         f"whose pages are its z planes ([z, y, x]). {others}")
    return lead[0] if lead else 1


class _Stack:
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
        f.hold(first, PEEK)
        try:
            page0 = _Ifd(f, first, self._order, self._big, text=True)
        finally:
            f.drop()
        self._layout = page0.layout()
        nx, ny, bits, fmt, samples, compression, photometric, fill, predictor, tiled, orientation, reduced, rps = \
            self._layout
        if tiled:
            raise ValueError(f"{url}: the pages are tiled; {NAME} reads pages stored in strips (tiff-tiled-http "
                             "reads tiles by range)")
        if samples != 1 or photometric not in (0, 1):
            raise ValueError(f"{url}: {samples} samples per pixel, photometric {photometric}; {NAME} reads grey "
                             "pages (1 sample, photometric 0 or 1)")
        if fmt not in KINDS or bits not in (8, 16, 32, 64) or (fmt == 3 and bits == 8) or nx < 1 or ny < 1:
            raise ValueError(f"{url}: {nx}x{ny} pages of {bits}-bit samples of TIFF sample format {fmt}; {NAME} "
                             "reads 8, 16, 32 and 64-bit integers and 16, 32 and 64-bit floats")
        if compression != 1 and compression not in CODECS:
            raise ValueError(f"{url}: pages stored with TIFF compression {compression}; {NAME} reads uncompressed "
                             "pages (1) and " + ", ".join(f"{name} ({c})" for c, (name, _) in sorted(CODECS.items())))
        if rps < 1:
            raise ValueError(f"{url}: the first page states 0 rows per strip")
        if fill != 1 or orientation != 1 or predictor not in (1, 2) or (predictor == 2 and fmt == 3):
            raise ValueError(f"{url}: fill order {fill}, orientation {orientation}, predictor {predictor} on sample "
                             f"format {fmt}; {NAME} reads pages of fill order 1 and orientation 1, with no "
                             "predictor or horizontal differencing (2) of integers")
        self._stored = np.dtype(f"{self._order}{KINDS[fmt]}{bits // 8}")
        self.dtype = self._stored.newbyteorder("=")
        self._ny, self._nx, self._rps, self._compression, self._predictor = ny, nx, rps, compression, predictor
        self._strips_per_page = -(-ny // rps)
        # per page whose IFD the walk has reached: where the IFD is, and its strips (offsets, byte counts)
        self._ifd_at: list[int] = []
        self._strips: list[tuple[np.ndarray, np.ndarray]] = []
        self._next = first              # where the IFD of page len(_ifd_at) is; 0 at the chain's end
        self._seen: set[int] = set()
        stated = _stated(page0.text, ny, nx, url)
        self._nz = stated if stated is not None else 0     # 0: not known yet, the walk below counts
        if stated is not None and stated > 1 and page0.next == 0:
            raise ValueError(f"{url}: the first page's description states {stated} planes, but the file has "
                             "one IFD: the planes are one block of pixels behind a single page (a stack written "
                             f"with truncate, or by ImageJ over 4 GB), which {NAME} does not read "
                             "(tiff-zip-member-krokicki-577 does)")
        self._keep(page0)
        if stated is None:              # the file does not say how many pages it has: count them
            while self._next:
                self._step(None)
            self._nz = len(self._ifd_at)
        if count is not None and count != self._nz:
            how = "its first page's description states" if stated is not None else "its IFD chain has"
            raise ValueError(f"{url}: params.count says {count} page(s); {how} {self._nz}")
        if self._nz > 1 and not 0 < page0.next < f.size:
            raise ValueError(f"{url}: the first IFD names byte {page0.next} as the second, outside the file "
                             f"({f.size} B), which states {self._nz} pages: the file is cut short")
        self._f.drop()
        self.shape: tuple[int, ...] = (self._nz, ny, nx) if self._nz > 1 else (ny, nx)
        self.axes = "zyx" if self._nz > 1 else "yx"
        # the cheapest unit: rows by range of an uncompressed page; a compressed page's strips lie together and
        # come in one request, so its plane; a file the server only gives whole is staged
        self.access = "file" if not f.ranged else "chunk" if compression == 1 else "plane"

    # -- the chain

    def _keep(self, ifd: _Ifd) -> None:
        """Take `ifd` as the IFD of the next page: it must describe a page like the first, with its strips inside
        the file, and end the chain exactly when it is the last page."""
        k, url, f = len(self._ifd_at), self._f.url, self._f
        if ifd.layout() != self._layout:
            raise ValueError(f"{url}: page {k} (IFD at byte {ifd.offset}) is not like the first (width, length, "
                             "bits, sample format, samples, compression, photometric, fill order, predictor, tiled, "
                             f"orientation, reduced, rows per strip: {ifd.layout()} against {self._layout}); "
                             f"{NAME} reads a stack of equal pages, not a pyramid or a file of several images")
        offsets = ifd.tags.get(STRIP_OFFSETS, np.empty(0, np.int64))
        counts = ifd.tags.get(STRIP_COUNTS, np.empty(0, np.int64))
        n = self._strips_per_page
        if len(offsets) != n or len(counts) != n or (offsets < 0).any() or (counts < 0).any() or (
                offsets + counts > f.size).any():
            raise ValueError(f"{url}: page {k} (IFD at byte {ifd.offset}) has {len(offsets)} strip offsets and "
                             f"{len(counts)} byte counts for {n} strips of {self._rps} rows, or strips outside "
                             f"the file ({f.size} B)")
        if self._compression == 1:
            rows = np.minimum(self._rps, self._ny - np.arange(n) * self._rps)
            if (counts != rows * self._nx * self._stored.itemsize).any():
                raise ValueError(f"{url}: page {k} (IFD at byte {ifd.offset}): the byte counts of its "
                                 f"uncompressed strips are not those of {self._rps} rows of {self._nx} "
                                 f"{self._stored.name} samples")
        if self._nz and (ifd.next == 0) != (k == self._nz - 1):
            raise ValueError(f"{url}: the first page's description states {self._nz} pages, but "
                             + (f"the IFD chain ends at page {k} (IFD at byte {ifd.offset})" if ifd.next == 0 else
                                f"the IFD of page {k}, the last, names another at byte {ifd.next}: the file has "
                                "more pages, perhaps a second image"))
        self._seen.add(ifd.offset)
        if ifd.next and (ifd.next in self._seen or ifd.next >= f.size):
            raise ValueError(f"{url}: the IFD of page {k} at byte {ifd.offset} names byte {ifd.next} as the next, "
                             f"which is an IFD already visited or lies outside the file ({f.size} B)")
        self._ifd_at.append(ifd.offset)
        self._strips.append((offsets, counts))
        self._next = ifd.next

    def _step(self, target: int | None) -> None:
        """Read the IFD of the next page. Where the IFDs so far lie less than BLOCK apart, the file is taken from
        here in one run, as long as the pages up to `target` (None: all) are expected to be, RUN at most."""
        f, at, k = self._f, self._next, len(self._ifd_at)
        if not f.holds(at):
            stride = at - self._ifd_at[-1]
            ahead = PEEK
            if 0 < stride <= BLOCK:
                left = k + 2 if target is None else target - k + 1    # counting: runs that grow with the walk
                ahead = min(RUN, max(PEEK, left * stride + PEEK))
            f.hold(at, ahead)
        self._keep(_Ifd(f, at, self._order, self._big))

    def _reach(self, k: int) -> None:
        """Walk the chain until page k's IFD is known."""
        try:
            while len(self._ifd_at) <= k:
                if not self._next:      # only a file that states no shape gets here, and its count was walked
                    raise ValueError(f"{self._f.url}: the IFD chain ends after {len(self._ifd_at)} pages")
                self._step(k)
        finally:
            self._f.drop()

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, y, x)
        sel = region.get("z", slice(None))
        if isinstance(sel, slice):
            ks = range(self._nz)[sel]
            if len(ks):
                self._reach(max(ks[0], ks[-1]))     # one walk for the whole range
            planes = [self._plane(k, y, x) for k in ks]
            return np.stack(planes) if planes else np.empty((0, self._ny, self._nx), self.dtype)[:, y, x]
        return self._plane(range(self._nz)[sel], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """Rows y of page k, from the strips that hold them, then columns x of them."""
        ny, nx = self._ny, self._nx
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        self._reach(k)
        block = self._rows(k, lo, hi)
        if not isinstance(y, slice):
            return block[0, x]
        picked = block if rows.step == 1 else block[np.arange(rows.start, rows.stop, rows.step) - lo]
        return picked[:, x]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi of page k as (hi - lo, nx) in native byte order."""
        f, nx, rps, stored = self._f, self._nx, self._rps, self._stored
        offsets, counts = self._strips[k]
        s0, s1 = lo // rps, (hi - 1) // rps
        top = s0 * rps                  # the first row of what is read
        o, c = offsets[s0:s1 + 1], counts[s0:s1 + 1]
        row_bytes = nx * stored.itemsize
        if self._compression == 1:
            if (o[:-1] + c[:-1] == o[1:]).all():        # one run: the rows asked for, as one range
                parts, top = [f.at(int(o[0]) + (lo - s0 * rps) * row_bytes, (hi - lo) * row_bytes)], lo
            else:
                parts = [f.at(int(a), int(n)) for a, n in zip(o, c)]
        else:
            start, end = int(o.min()), int((o + c).max())
            if end - start <= 2 * int(c.sum()) + PEEK:   # the strips lie together: one read
                run = f.at(start, end - start)
                parts = [run[int(a) - start:int(a) - start + int(n)] for a, n in zip(o, c)]
            else:
                parts = [f.at(int(a), int(n)) for a, n in zip(o, c)]
            decode = CODECS[self._compression][1]
            for i, part in enumerate(parts):
                want = min(rps, self._ny - (s0 + i) * rps) * row_bytes
                try:
                    plain = bytes(decode(part))
                except Exception as e:
                    raise ValueError(f"{f.url}: strip {s0 + i} of page {k} ({len(part)} B at byte {int(o[i])}) "
                                     f"does not decode as {CODECS[self._compression][0]}: {e}") from None
                if len(plain) < want:
                    raise ValueError(f"{f.url}: strip {s0 + i} of page {k} decodes to {len(plain)} B, not the "
                                     f"{want} B of its rows")
                parts[i] = plain[:want]
        block = np.frombuffer(b"".join(parts), stored).reshape(-1, nx).astype(self.dtype, copy=False)
        if self._predictor == 2:        # horizontal differencing: each sample is stored as its step from the left
            block = np.cumsum(block, axis=1, dtype=self.dtype)
        return block[lo - top:hi - top]


def open_array(src: Source, io: IO) -> Array:
    count = src.params.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, got {count!r}")
    if len(src.urls) != 1 or "::" in src.urls[0].split("://", 1)[-1]:
        raise ValueError(f"{NAME} reads one TIFF at one plain url, got {list(src.urls)}")
    return _Stack(_File(io, src.urls[0]), count)
