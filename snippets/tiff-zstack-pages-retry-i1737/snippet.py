"""One z stack in one multi-page TIFF at a plain http URL, as zyx in the file's own dtype: every page is one z
plane, in file order. Two kinds of file, told by the file itself, on a host that refuses connections for minutes:

- an ImageJ TIFF whose pages are stored raw (uint8, one strip a page, 0.4 to 1.4 GB): a row is a byte range, so
  a read asks for the rows it covers of the planes it names and nothing of the file is staged. The number of
  pages is the ImageJ header's `images=N`, counted against the file's IFDs and its size. A header that counts
  the pages as its slices is a z stack by itself; one that counts them as channels or frames, or under no name
  (`images=508 / channels=508`), is a z stack where the binding says so (`axes: zyx`);
- a plain multi-page TIFF without an ImageJ header whose pages are compressed (uint16, LZW, one strip a page,
  13 to 32 MB): its IFDs lie between its pages, so counting them touches every part of the file, and a file of
  up to 64 MiB is taken whole into the job's block cache at open, 8 MiB a request. A read then decodes the
  strips its rows lie in.

Every step that makes requests (the size request, the header and the IFDs, each chunk of a file taken whole, each
read of rows or strips) is tried again when it fails in transit: a refused or dropped connection, a proxy that
answers 502 for the host, a timeout, a 5xx, 429 or 408 answer, a body of the wrong length. At least 8 tries, and
further ones until half an hour has passed since the step first failed, on top of the tries `io` makes of each
request. An error that stays names the url.
"""
import operator
import struct
import time
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-zstack-pages-retry-i1737"
HYPERSTACKS = "tiff-imagej-hyperstack-palette-range-i1652"     # the reader of channels, frames and palette pages
WAITS = (2, 4, 8, 16, 32, 64, 64)   # seconds before each of the first further tries of a step that failed in transit
LATER = 64                          # seconds before each try after those
PATIENCE = 1800                     # seconds from a step's first failure in which it is tried again past WAITS
WALKS = 2                           # times the IFDs are walked before what a walk found wrong is an error
WINDOW = 1 << 20                    # bytes of the file's structure read at once: one of `io`'s blocks
WHOLE = 64 << 20                    # a file up to this size is taken whole where its IFDs lie all through it ...
RUN = 8 << 20                       # ... in range requests of this size, four at a time
SPREAD = 3                          # pieces of structure an open reads before it takes such a file whole
BATCH = 64 << 20                    # bytes of rows or strips asked for in one call, of a read that covers more
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE_NUMBERS = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}                                    # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
# the compressions decoded here: each strip is one stream that holds whole rows
DECODERS: dict[int, Callable[[bytes], bytes]] = {5: imagecodecs.lzw_decode, 8: imagecodecs.zlib_decode,
                                                 32946: imagecodecs.zlib_decode, 32773: imagecodecs.packbits_decode}
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
# ImageJ's unit= of the calibration, where it is a length a voxel of a micrograph can have. `inch` is not among
# them: it is what a file says whose resolution tags were never a calibration
UNITS_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7, "m": 1e9}
SUBFILE, WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, \
    ROWS_PER_STRIP, BYTE_COUNTS, X_RESOLUTION, Y_RESOLUTION, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, DEPTH = (
        254, 256, 257, 258, 259, 262, 266, 270, 273, 274, 277, 278, 279, 282, 283, 317, 322, 324, 339, 32997)
DEFAULTS = {SUBFILE: 0, COMPRESSION: 1, PHOTOMETRIC: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1,
            FORMAT: 1, DEPTH: 1}                                    # the value of a tag a page may leave out
LETTERS = {"slices": "z", "channels": "c", "frames": "t", "images": "?"}   # the axis an ImageJ count names
T = TypeVar("T")

Tags = dict[int, list[tuple[int, int, bytes]]]      # an IFD's entries by tag: (field type, count, value field)
Table = tuple[int, np.ndarray, np.ndarray]          # a page's strips: rows a strip, their offsets, their byte counts
Piece = tuple[int, int, int, int, int]              # of a strip: bytes [start, end), the rows they hold, of which
#                                                     wanted: the first, and how many


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection refused,
    dropped or cut inside a body, a proxy that answers 502 for the host), 5xx, 429 and 408 answers, a connection
    error or timeout raised bare, and the plain OSError that `io` and this reader raise for a body of the wrong
    length. Told by class name, since a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    if isinstance(e, (ConnectionError, TimeoutError)):
        return True
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again while it fails in transit: after each of WAITS, then every LATER seconds until
    PATIENCE seconds have passed since its first failure. Any other error (the byte cap, a host that is not
    allowed, a 404, NeedsFetch, what a file holds) is raised at once. What still fails names `url`."""
    failed, first = 0, 0.0
    while True:
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            now = time.monotonic()
            first = now if failed == 0 else first
            failed += 1
            if failed > len(WAITS) and now - first >= PATIENCE:
                said = " ".join(str(e).split())         # on one line, whatever the client's message is
                raise TransitFailure(f"{url}: {type(e).__name__}: {said} (still failing on try {failed}, "
                                     f"{now - first:.0f} s after the first failure)") from e
        time.sleep(WAITS[failed - 1] if failed <= len(WAITS) else LATER)


class _Stack:
    def __init__(self, io: IO, url: str, axes: str | None):
        self._io, self._url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)   # several ranges in one call, where there
        self._local: Path | None = None             # the whole file, where its host cannot be read by range
        self._window: tuple[int, bytes] = (0, b"")  # the bytes last read for the file's structure, and where
        self._opening, self._misses = True, 0       # the pieces of structure the open has read
        try:
            self._size: int = _retry(self._measure, url)
        except NeedsFetch:      # a host that gives no size
            self._stage()

        head = self._at(0, 16) if self._size >= 16 else b""
        self._order = "<" if head[:2] == b"II" else ">"
        version = struct.unpack(self._order + "H", head[2:4])[0] if head[:2] in (b"II", b"MM") else 0
        if version == 42:
            self._big, first = False, struct.unpack(self._order + "I", head[4:8])[0]
        elif version == 43 and struct.unpack(self._order + "HH", head[4:8]) == (8, 0):
            self._big, first = True, struct.unpack(self._order + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{url}: not a TIFF: its {self._size} bytes start with {head[:8]!r}")

        tags, following = self._ifd(first, 0)
        self._kind = self._what(tags, 0)
        ny, nx = self._kind[0], self._kind[1]
        self._packed = self._kind[4] != 1           # compressed strips: decoded whole, not cut by byte range
        self._stored = np.dtype(f"{self._order}{KINDS[self._kind[3]]}{self._kind[2] // 8}")   # as the file holds it
        self.dtype = self._stored.newbyteorder("=")                                           # the file's own type
        how = "stored raw" if not self._packed else (
            f"stored as {COMPRESSIONS[self._kind[4]]}" + (" with the horizontal predictor" * (self._kind[5] == 2)))
        has = f"page 0 is {ny} x {nx} {self.dtype}, {how}"
        frame = self._frame = ny * nx * self._stored.itemsize

        texts = [self._values(field).split(b"\0")[0].decode("utf-8", "replace")
                 for field in tags.get(DESCRIPTION, []) if field[0] == 2]
        header = next((_pairs(text) for text in texts if text.startswith("ImageJ=")), None)
        self._tables: list[Table] = [self._strips(tags, 0)]
        self._second = self._next = following       # the second IFD, and the next to read; 0 behind the last
        self._run = False                           # an ImageJ stack behind one IFD
        self._count: int | None = None              # the pages a header states; None where the file has none
        if header is None:
            # no header says what the pages are or how many: the chain of IFDs is the count
            self._plain(texts, has)
            self._says, named = f"the file has no ImageJ header (its description says {_quoted(texts)})", ""
            self._page(None)
            self._npages = len(self._tables)
            self._says += f" and {self._npages} page(s)"
        else:
            self._npages, self._says, named = self._counted(header, has)
            self._count = self._npages
            if not self._packed and self._npages * frame > self._size:
                raise ValueError(f"{url}: {self._says}, and {self._npages} pages of {frame} bytes ({has}) are more "
                                 f"than the file's {self._size} bytes, which hold {self._size // frame} such pages "
                                 "at most: the file is cut short, or the header is not this file's")
            # ImageJ gives a stack that no 32-bit offset reaches the end of one IFD and writes the pages one
            # behind the other from page 0's offset: such a file has no other IFD to read
            self._run = following == 0 and self._npages > 1
            if self._run:
                rps, offsets, _ = self._tables[0]
                if self._packed or (len(offsets) > 1 and np.any(np.diff(offsets) != rps * nx * self._stored.itemsize)):
                    raise ValueError(f"{url}: {self._says}, the file has one IFD and page 0's strips "
                                     + ("are compressed" if self._packed else "do not follow each other")
                                     + ": where the other pages lie is not stated")
                if int(offsets[0]) + self._npages * frame > self._size:
                    raise ValueError(f"{url}: {self._says}, the file has one IFD, and {self._npages} pages of "
                                     f"{frame} bytes from offset {int(offsets[0])} pass the file's {self._size} "
                                     "bytes: it is cut short")
            elif self._npages == 1 and following:
                raise ValueError(f"{url}: {self._says}, one page, and the file has more (a second IFD at offset "
                                 f"{following}; its {self._size} bytes hold {self._size // frame} such pages at "
                                 "most): another series, or a header that is not the file's")
            # ImageJ and tifffile leave the IFDs of pages 1.. together behind every page's pixels, which is when
            # what follows the second IFD is too short to hold the other pages: they are read here, each
            # compared with page 0, and counted. So are the IFDs of compressed pages, wherever they lie. IFDs
            # that lie between raw pages are walked only as far as a read needs, and are counted by the read
            # that names the last page.
            elif following and (self._packed or self._size - following < (self._npages - 1) * frame):
                self._page(self._npages - 1)

        self.axes = _named(url, axes, self._npages, named, self._says, has)
        self.shape: tuple[int, ...] = (self._npages, ny, nx) if self._npages > 1 else (ny, nx)
        spacing = self._calibration(tags, header) if header is not None else {}
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: spacing[axis] for axis in self.axes} if all(axis in spacing for axis in self.axes) else None)
        # what a read costs: the file where it had to be staged; the plane where a page is one compressed strip;
        # else the rows (or the strips of rows) the box covers
        whole_pages = self._packed and self._tables[0][0] >= ny
        self.access = "file" if self._local is not None else "plane" if whole_pages else "chunk"
        self._window, self._opening = (0, b""), False   # nothing but the offsets is held between open and a read

    # -- bytes

    def _measure(self) -> int:
        with self._io.open(self._url) as fh:
            return fh.seek(0, 2)

    def _stage(self) -> None:
        """Take the file whole: its host gives no size or ignores Range, so it cannot be read in part."""
        self._local = _retry(lambda: self._io.fetch(self._url), self._url)
        self._size = self._local.stat().st_size

    def _once(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes [start, end) of each span, asked for once: all at once where `io` can. A body of another
        length than asked for is a plain OSError, which is tried again where it came from a host."""
        bodies: list[bytes | None]
        if self._local is not None:
            with open(self._local, "rb") as fh:
                bodies = [_span(fh, start, end) for start, end in spans]
        elif self._many is not None:
            bodies = self._many([(self._url, start, end) for start, end in spans])
        else:
            with self._io.open(self._url) as fh:
                bodies = [_span(fh, start, end) for start, end in spans]
        for (start, end), body in zip(spans, bodies):
            if body is None or len(body) != end - start:
                message = (f"{self._url}: {0 if body is None else len(body)} of the {end - start} bytes at offset "
                           f"{start} came, of a file of {self._size} bytes")
                raise OSError(message) if self._local is None else ValueError(message + " (the staged copy)")
        return [body for body in bodies if body is not None]

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes of each span, the request tried again while it fails in transit. `io` keeps the blocks that
        came, so a further try asks for those that did not."""
        try:
            return _retry(lambda: self._once(spans), self._url)
        except NeedsFetch:      # a host that ignores Range says so at its first range request
            self._stage()
            return self._once(spans)

    def _take_whole(self) -> None:
        """The whole file into the job's block cache, RUN bytes a request and four requests a step, each step
        tried again by itself: what the walk of IFDs that lie all through a file would ask for a block at a time."""
        for at in range(0, self._size, 4 * RUN):
            if self._local is not None:     # the host ignored Range: the file was staged instead
                return
            self._get([(start, min(self._size, start + RUN))
                       for start in range(at, min(self._size, at + 4 * RUN), RUN)])

    def _at(self, offset: int, count: int) -> bytes:
        """`count` bytes of the file's structure at `offset`, from what was last read where that holds them: the
        block of the file they start in, and what follows as far as they reach."""
        if offset < 0 or offset + count > self._size:
            raise ValueError(f"{self._url}: the TIFF points at bytes {offset} to {offset + count} of a file of "
                             f"{self._size} bytes: it is cut short or not a TIFF")
        start, held = self._window
        if not (start <= offset and offset + count <= start + len(held)):
            self._misses += 1
            if self._opening and self._misses == SPREAD + 1 and self._size <= WHOLE:
                self._take_whole()      # the structure lies all through the file: every block of it is needed
            start = offset // WINDOW * WINDOW
            held = self._get([(start, min(self._size, max(offset + count, start + WINDOW)))])[0]
            self._window = (start, held)
        return held[offset - start:offset - start + count]

    # -- structure

    def _ifd(self, offset: int, page: int) -> tuple[Tags, int]:
        """The entries of the IFD at `offset` by tag and the next IFD's offset. A tag may come twice."""
        o = self._order
        count_fmt, entry, offset_fmt = ("Q", 20, "Q") if self._big else ("H", 12, "I")
        try:
            n = struct.unpack(o + count_fmt, self._at(offset, struct.calcsize(count_fmt)))[0]
            body = self._at(offset + struct.calcsize(count_fmt), n * entry + struct.calcsize(offset_fmt))
        except ValueError as e:
            raise ValueError(f"{e} (the IFD of page {page})") from None
        tags: Tags = {}
        for i in range(n):
            tag, kind = struct.unpack(o + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(o + offset_fmt, body[i * entry + 4:i * entry + 4 + struct.calcsize(offset_fmt)])[0]
            tags.setdefault(tag, []).append((kind, count, body[i * entry + entry // 2 + 2:(i + 1) * entry]))
        return tags, struct.unpack(o + offset_fmt, body[n * entry:])[0]

    def _values(self, field: tuple[int, int, bytes]) -> bytes:
        """The bytes of a field's values: in the field itself when they fit, else where it points."""
        kind, count, value = field
        size = SIZES.get(kind, 1) * count
        if size <= len(value):
            return value[:size]
        return self._at(struct.unpack(self._order + ("Q" if self._big else "I"), value)[0], size)

    def _whole(self, tags: Tags, tag: int) -> np.ndarray | None:
        """The whole numbers of a tag; None where the IFD has none and the tag no default."""
        if tag not in tags:
            return None if tag not in DEFAULTS else np.array([DEFAULTS[tag]], np.int64)
        field = tags[tag][0]
        if field[0] not in WHOLE_NUMBERS:
            raise ValueError(f"{self._url}: tag {tag} has field type {field[0]}, not whole numbers")
        return np.frombuffer(self._values(field), self._order + WHOLE_NUMBERS[field[0]]).astype(np.int64)

    def _what(self, tags: Tags, page: int) -> tuple[int, int, int, int, int, int]:
        """(rows, columns, bits, sample format, compression, predictor) of a grey page of one sample a pixel, in
        strips, top row first, stored raw or as one of DECODERS. Raises ValueError, with what the page is, for
        any other."""
        url = self._url

        def one(tag: int) -> int:
            values = self._whole(tags, tag)
            return -1 if values is None or len(values) == 0 else int(values[0])

        ny, nx, bits, kind, samples = one(LENGTH), one(WIDTH), one(BITS), one(FORMAT), one(SAMPLES)
        if ny < 1 or nx < 1:
            raise ValueError(f"{url}: page {page} states no size (ImageLength {ny}, ImageWidth {nx})")
        pixels = f"page {page} is {ny} x {nx}, {samples} sample(s) of {bits} bits (SampleFormat {kind})"
        if samples != 1 or one(DEPTH) != 1 or one(PHOTOMETRIC) not in (0, 1):
            photometric = PHOTOMETRICS.get(one(PHOTOMETRIC), one(PHOTOMETRIC))
            raise ValueError(f"{url}: {pixels}, photometric {photometric}, depth {one(DEPTH)}: {NAME} reads grey "
                             f"pages of y x pixels, one sample each; palette pages are {HYPERSTACKS}'s")
        if kind not in KINDS or bits not in (8, 16, 32, 64) or (kind == 3 and bits == 8):
            raise ValueError(f"{url}: {pixels}: {NAME} reads whole numbers of 8 to 64 bits and floats of 16 to 64")
        compression, predictor = one(COMPRESSION), one(PREDICTOR)
        tiled = TILE_WIDTH in tags or TILE_OFFSETS in tags
        known = compression == 1 or compression in DECODERS
        differenced = predictor == 2 and compression != 1 and kind != 3     # each row as differences along x
        if not known or not (predictor == 1 or differenced) or one(FILL_ORDER) != 1 or tiled:
            stored = (f"compression {COMPRESSIONS.get(compression, compression)}, predictor {predictor}, fill "
                      f"order {one(FILL_ORDER)}" + (", in tiles" if tiled else ""))
            raise ValueError(f"{url}: {pixels}, stored with {stored}: {NAME} reads pages in strips, stored raw "
                             "(their rows are byte ranges) or as LZW, deflate or PackBits, with no predictor or "
                             "the horizontal one of whole numbers")
        if one(ORIENTATION) != 1:
            raise ValueError(f"{url}: {pixels} with Orientation {one(ORIENTATION)}: {NAME} gives the rows as "
                             "stored, top row first")
        if one(SUBFILE) & 5:
            raise ValueError(f"{url}: {pixels} and NewSubfileType {one(SUBFILE)}, a reduced copy or a mask of "
                             "another page: the pages are not the planes of one stack")
        return ny, nx, bits, kind, compression, predictor

    def _strips(self, tags: Tags, page: int) -> Table:
        """(rows per strip, each strip's offset, each strip's byte count) of a page whose strips hold whole rows
        and lie inside the file. A raw strip must be as long as its rows, so that a row is a byte range. Raises
        ValueError for any other."""
        ny, nx = self._kind[0], self._kind[1]
        per = self._whole(tags, ROWS_PER_STRIP)
        rps = ny if per is None or len(per) == 0 else max(1, min(int(per[0]), ny))
        offsets, counts = self._whole(tags, OFFSETS), self._whole(tags, BYTE_COUNTS)
        want = [(min(ny, top + rps) - top) * nx * self._stored.itemsize for top in range(0, ny, rps)]
        if offsets is None or len(offsets) != len(want):
            raise ValueError(f"{self._url}: page {page} has {0 if offsets is None else len(offsets)} strip "
                             f"offset(s) for {ny} rows in strips of {rps}: {len(want)} are needed")
        if not self._packed:
            if counts is not None and counts.tolist() != want:
                raise ValueError(f"{self._url}: page {page}'s strips are not whole rows stored raw: their byte "
                                 f"counts are {counts[:4].tolist()}..., and {rps} row(s) of {nx} {self.dtype} are "
                                 f"{want[0]}")
            counts = np.array(want, np.int64)
        elif counts is None or len(counts) != len(want) or int(counts.min()) < 1:
            raise ValueError(f"{self._url}: page {page} is compressed and states "
                             f"{'no byte counts' if counts is None else f'the byte counts {counts[:4].tolist()}...'} "
                             f"for its {len(want)} strip(s): where a strip ends is not stated")
        last = int((offsets + counts).max())
        if int(offsets.min()) < 8 or last > self._size:
            raise ValueError(f"{self._url}: page {page}'s strips lie at bytes {int(offsets.min())} to {last} of a "
                             f"file of {self._size} bytes: it is cut short")
        return rps, offsets, counts

    def _plain(self, texts: list[str], has: str) -> None:
        """Raises ValueError for a file without an ImageJ header whose description says what its pages are in
        another way: those are other readers'."""
        for text in texts:
            start = text.lstrip()[:2000]
            if start.startswith("<?xml") or "<OME" in start:
                raise ValueError(f"{self._url}: an OME-TIFF ({has}): its description is OME-XML, which says what "
                                 f"the pages are (channels, z, t). {NAME} reads an ImageJ header or a file that "
                                 "states nothing; an OME-TIFF is other readers'")
            if start.startswith("{") and '"shape"' in start:
                raise ValueError(f"{self._url}: a tifffile shaped TIFF ({has}): its description says "
                                 f"{text[:200]!r}, the shape its pages make up. That is tiff-shaped-pages-i676's")

    def _counted(self, header: dict[str, str], has: str) -> tuple[int, str, str]:
        """The number of pages an ImageJ header states, the header in words, and the count it gives them under:
        `slices`, `channels`, `frames`, `images` where it names none, `` for a file of one page. Raises
        ValueError for a header that counts several axes."""

        def number(key: str) -> int:
            text = header.get(key, "1")
            if not text.isdigit() or int(text) < 1:
                raise ValueError(f"{self._url}: the ImageJ header says {key}={text!r}, not a count ({has})")
            return int(text)

        images = number("images")
        counts = [(key, number(key)) for key in ("frames", "slices", "channels")]
        named = {key: header[key] for key in ("images", "slices", "frames", "channels") if key in header}
        says = "the ImageJ header says " + (", ".join(f"{k}={v}" for k, v in named.items()) or "nothing of pages")
        above = [(key, n) for key, n in counts if n > 1]
        product = int(np.prod([n for _, n in counts], dtype=np.int64))
        if len(above) > 1 or (product != images and above):
            raise ValueError(f"{self._url}: {says} ({has}): {NAME} reads one stack, a header that counts its "
                             "images along one axis (images=303, slices=303; images=303, channels=303). Several "
                             f"counts above 1, or counts that are not the images, are {HYPERSTACKS}'s, which "
                             "gives such a file an axis for each count")
        if images == 1:
            return 1, says, ""
        return images, says, above[0][0] if above else "images"

    def _calibration(self, tags: Tags, header: dict[str, str]) -> dict[str, float]:
        """nm per pixel along x, y and z, each where the ImageJ calibration states it in a unit of length: the
        resolution tags count pixels per `unit`, and `spacing` is the distance of the planes in it."""
        scale = UNITS_NM.get(header.get("unit", "").strip().lower())
        found: dict[str, float] = {}
        if scale is None:
            return found
        for axis, tag in (("x", X_RESOLUTION), ("y", Y_RESOLUTION)):
            if tag in tags and tags[tag][0][0] == 5 and tags[tag][0][1] == 1:
                pixels, per = struct.unpack(self._order + "II", self._values(tags[tag][0]))
                if pixels > 0 and per > 0:
                    found[axis] = scale * per / pixels
        try:
            if float(header.get("spacing", "")) > 0:
                found["z"] = scale * float(header["spacing"])
        except ValueError:
            pass
        return found

    def _page(self, k: int | None) -> Table:
        """The strips of page k; with None, of the last page of a file whose count no header states. The IFDs
        are walked as far as that. A walk that finds something wrong (fewer or more pages than the header
        states, a page unlike page 0, an IFD that points outside the file) starts again from the second IFD with
        nothing kept of what it read, and what the last walk finds is the error."""
        if self._run and k is not None:
            rps, offsets, counts = self._tables[0]
            return rps, offsets + k * self._frame, counts
        problem: ValueError | None = None
        for _ in range(WALKS):
            try:
                self._walk(k)
                return self._tables[-1 if k is None else k]
            except ValueError as e:
                problem = e
                del self._tables[1:]
                self._next, self._window = self._second, (0, b"")
        raise ValueError(f"{problem} (the same on the last of {WALKS} walks of the file's IFDs)") from problem

    def _walk(self, k: int | None) -> None:
        """Read IFDs until page k's is held, or to the end of the chain (None). Each page must be a page like
        page 0, and the walk compares the number of pages with the one a header states when it gets to the
        last."""
        most = f"its {self._size} bytes hold {self._size // self._frame} such pages at most"
        visited: set[int] = set()
        while (k is None and self._next) or (k is not None and len(self._tables) <= k):
            page = len(self._tables)
            if self._next == 0:
                raise ValueError(f"{self._url}: {self._says}, {self._count} pages, and the chain of IFDs ends "
                                 f"after {page} ({most})")
            if self._next in visited or page > self._size // 18:    # an IFD of one entry is 18 bytes
                raise ValueError(f"{self._url}: the chain of IFDs comes back to offset {self._next} after "
                                 f"{page} pages: it has no end")
            visited.add(self._next)
            tags, following = self._ifd(self._next, page)
            what = self._what(tags, page)
            if what != self._kind:
                raise ValueError(f"{self._url}: page {page} is {what[0]} x {what[1]} of {what[2]} bits "
                                 f"(compression {COMPRESSIONS.get(what[4], what[4])}, predictor {what[5]}), page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype} (compression "
                                 f"{COMPRESSIONS.get(self._kind[4], self._kind[4])}, predictor {self._kind[5]}): the "
                                 "pages are not the planes of one stack")
            self._tables.append(self._strips(tags, page))
            self._next = following
            if len(self._tables) == self._count and following:
                raise ValueError(f"{self._url}: {self._says}, {self._count} pages, and the file has more (a "
                                 f"further IFD at offset {following}; {most}): another series, or a header that "
                                 "is not the file's")

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        try:
            return self._read(region)
        finally:
            self._window = (0, b"")

    def _read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._url}: region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        ny, nx = self.shape[-2:]
        z = region.get("z", slice(None)) if "z" in self.axes else 0
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        pages = (list(range(self._npages)[z]) if isinstance(z, slice)
                 else [range(self._npages)[operator.index(z)]])          # IndexError when out of range, like numpy
        rows = range(ny)[y] if isinstance(y, slice) else [range(ny)[operator.index(y)]]
        columns = x if isinstance(x, slice) else range(nx)[operator.index(x)]
        if not pages or len(rows) == 0:
            block = np.empty((len(pages), len(rows), nx), self.dtype)[:, :, columns]
        else:
            lo, hi = min(rows), max(rows) + 1
            block = self._rows(pages, lo, hi, columns)
            if list(rows) != list(range(lo, hi)):       # a step, or rows asked for backwards
                block = block[:, np.asarray(rows) - lo]
        if not isinstance(y, slice):
            block = block[:, 0]
        return block if isinstance(z, slice) else block[0]

    def _rows(self, pages: list[int], lo: int, hi: int, columns: int | slice) -> np.ndarray:
        """Rows [lo, hi) of each page at `columns`, as (pages, rows, columns): of raw pages the rows' own bytes,
        of compressed ones the strips the rows lie in, BATCH bytes of pages asked for together."""
        kept = np.empty((0, self.shape[-1]), self.dtype)[:, columns].shape[1:]
        out = np.empty((len(pages), hi - lo, *kept), self.dtype)
        plans: list[list[Piece]] = []
        asked = 0
        for j, k in enumerate(pages):
            plans.append(self._pieces(k, lo, hi))
            asked += sum(end - start for start, end, _, _, _ in plans[-1])
            if asked >= BATCH or j == len(pages) - 1:
                self._fill(out[j + 1 - len(plans):j + 1], pages[j + 1 - len(plans):j + 1], plans, columns)
                plans, asked = [], 0
        return out

    def _pieces(self, k: int, lo: int, hi: int) -> list[Piece]:
        """What rows [lo, hi) of page k need of each strip they touch: of a raw strip the bytes of those rows,
        of a compressed one all of it."""
        rps, offsets, counts = self._page(k)
        ny, row = self.shape[-2], self.shape[-1] * self._stored.itemsize
        pieces: list[Piece] = []
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top, at = i * rps, int(offsets[i])
            a, b = max(lo, top), min(hi, top + rps)
            if self._packed:
                pieces.append((at, at + int(counts[i]), min(ny, top + rps) - top, a - top, b - a))
            else:
                pieces.append((at + (a - top) * row, at + (b - top) * row, b - a, 0, b - a))
        return pieces

    def _fill(self, out: np.ndarray, pages: list[int], plans: list[list[Piece]], columns: int | slice) -> None:
        """Fetch what `plans` name, bytes that follow each other in the file as one span, and put each page's
        rows into `out`."""
        nx = self.shape[-1]
        spans: list[list[int]] = []
        places: list[tuple[int, int]] = []          # per piece: its span and where in it the piece starts
        for start, end, _, _, _ in (piece for plan in plans for piece in plan):
            if spans and spans[-1][1] == start:
                places.append((len(spans) - 1, start - spans[-1][0]))
                spans[-1][1] = end
            else:
                spans.append([start, end])
                places.append((len(spans) - 1, 0))
        bodies = [memoryview(body) for body in self._get([(start, end) for start, end in spans])]
        place = iter(places)
        for j, plan in enumerate(plans):
            at = 0
            for start, end, held, first, wanted in plan:
                span, offset = next(place)
                body = bodies[span][offset:offset + end - start]
                rows = self._unpacked(body, held, pages[j]) if self._packed else (
                    np.frombuffer(body, self._stored).reshape(held, nx))
                out[j, at:at + wanted] = rows[first:first + wanted, columns]
                at += wanted

    def _unpacked(self, body: memoryview, rows: int, page: int) -> np.ndarray:
        """A compressed strip of `rows` rows of a page as (rows, columns) values."""
        nx, name = self.shape[-1], COMPRESSIONS[self._kind[4]]
        try:
            data = DECODERS[self._kind[4]](bytes(body))
        except Exception as e:
            raise ValueError(f"{self._url}: a strip of page {page} ({len(body)} bytes) does not decode as {name}: "
                             f"{type(e).__name__}: {e}") from e
        if len(data) < rows * nx * self._stored.itemsize:
            raise ValueError(f"{self._url}: a strip of page {page} ({len(body)} bytes of {name}) decodes to "
                             f"{len(data)} bytes, and its {rows} row(s) of {nx} {self.dtype} are "
                             f"{rows * nx * self._stored.itemsize}")
        values = np.frombuffer(data, self._stored, rows * nx).reshape(rows, nx)
        if self._kind[5] == 2:      # each row holds its first value and the differences that follow, wrapping
            values = np.cumsum(values.astype(self.dtype), axis=1, dtype=self.dtype)
        return values


def _span(fh: BinaryIO, start: int, end: int) -> bytes:
    fh.seek(start)
    data = b""
    while len(data) < end - start:
        more = fh.read(end - start - len(data))
        if not more:
            break
        data += more
    return data


def _pairs(text: str) -> dict[str, str]:
    """The key=value lines of an ImageJ description; of a key that comes twice, the first."""
    pairs: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip():
            pairs.setdefault(key.strip(), value.strip())
    return pairs


def _quoted(texts: list[str]) -> str:
    """A file's description as an error shows it: cut, and on one line."""
    return repr(" ".join(texts[0][:200].split())) if texts else "nothing"


def _named(url: str, given: str | None, npages: int, named: str, says: str, has: str) -> str:
    """The array's axes: zyx for a file of several pages, yx for one page. A file that says nothing against it
    (an ImageJ header that counts slices, a file without a header) has them by itself. A header that counts the
    pages as something else is a z stack only where `params.axes` says so. Raises ValueError with what the file
    counts and the value that fits."""
    own = "zyx" if npages > 1 else "yx"
    needed = named in ("channels", "frames", "images")
    if given == own or (given is None and not needed):
        return own
    if not needed:
        raise ValueError(f"{url}: params.axes {given!r} does not fit: {says} ({has}), and the array is {own!r}. "
                         f"That is the one value params.axes takes for this file, and it needs none: {NAME} "
                         f"reads a stack of z planes. A file whose pages are channels or frames is {HYPERSTACKS}'s")
    counted = f"{LETTERS[named]}={npages}, counted " + ("under no name" if named == "images" else f"as {named}")
    problem = "is needed" if given is None else f"{given!r} does not fit"
    raise ValueError(
        f"{url}: params.axes {problem}: {says} ({has}), so the file's one axis before y and x is {counted}, and "
        f"the header does not call it z. {NAME} reads a stack of z planes, and the one value that fits is "
        f"{own!r}: it says that the {npages} pages are the z planes of one volume, page k being plane k (nothing "
        "is reordered) and the header's spacing their distance. Set it where the record says so (a 3D stack of "
        "one channel, a z step). Pages that are channels or time points are "
        f"{HYPERSTACKS}'s, as cyx or tyx")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one stack, and got {len(src.urls)} urls: each file is its own "
                         "array, and a label is given the url of its own file")
    url = src.urls[0]
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and "::" in url[path:]:
        raise ValueError(f"{url}: {NAME} reads a file at a plain http url; an ImageJ TIFF that is a zip member "
                         f"is {HYPERSTACKS}'s")
    axes = src.params.get("axes")
    if axes is not None and not isinstance(axes, str):
        raise ValueError(f"{url}: params.axes is {axes!r}, not the string 'zyx'")
    return _Stack(io, url, axes)
