"""One ImageJ z stack in one plain multi-page TIFF at an http URL, as zyx in the file's own dtype: every page is
one z plane, in file order, stored raw, so a row is a byte range and nothing of the file is staged.

What the pages are comes from the ImageJ header, the description of page 0 that starts with `ImageJ=`
(`images=502 / slices=502`), and from nothing else: not from the Info text ImageJ keeps in another tag, which
may quote the header of an older file (`images=511`), and not from a param. The number of pages is counted on the
file: the IFDs of the other pages lie together behind the pixels in a file ImageJ wrote, and open reads every one
of them, compares each with page 0 and their number with the header's and with what the file's size can hold. A
walk that disagrees is made again before it is an error.

A read asks for the rows it covers of the planes it names, at the offsets each page's own IFD gives, and for
nothing else of the file.

Every step that makes requests (the size request, the header and the IFDs, each read of rows) is tried again
when it fails in transit: a timeout, a dropped or cut connection, a proxy or gateway error, a 5xx, 429 or 408
answer, a body of the wrong length. 8 tries over more than three minutes, on top of the tries `io` makes of each
request. An error that stays names the url.
"""
import operator
import struct
import time
from pathlib import Path
from typing import BinaryIO, Callable, TypeVar

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-imagej-zstack-range-retry-i1664"
HYPERSTACKS = "tiff-imagej-hyperstack-palette-range-i1652"     # the reader of channels, frames and palette pages
WAITS = (2, 4, 8, 16, 32, 64, 64)   # seconds before each further try of a step that failed in transit
WALKS = 2                           # times the IFDs are walked before what a walk found wrong is an error
WINDOW = 1 << 20                    # bytes asked for where a piece of the file's structure is not in what was last read
BATCH = 64 << 20                    # bytes of rows asked for in one call, of a read that covers more
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}                                    # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
# ImageJ's unit= of the calibration, where it is a length a voxel of a micrograph can have. `inch` is not among
# them: it is what a file says whose resolution tags were never a calibration
UNITS_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7, "m": 1e9}
WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, \
    ROWS_PER_STRIP, BYTE_COUNTS, X_RESOLUTION, Y_RESOLUTION, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, DEPTH = (
        256, 257, 258, 259, 262, 266, 270, 273, 274, 277, 278, 279, 282, 283, 317, 322, 324, 339, 32997)
DEFAULTS = {COMPRESSION: 1, PHOTOMETRIC: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1,
            DEPTH: 1}                                               # the value of a tag a page may leave out
T = TypeVar("T")

Tags = dict[int, list[tuple[int, int, bytes]]]      # an IFD's entries by tag: (field type, count, value field)


class TransitFailure(RuntimeError):
    """A step that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx, 429 and 408 answers, and the plain OSError
    that `io` and this reader raise for a body of the wrong length. Told by class name, since a snippet may not
    import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _retry(step: Callable[[], T], url: str) -> T:
    """`step()`, tried again after each of WAITS while it fails in transit; any other error (the byte cap, a
    host that is not allowed, a 404, NeedsFetch, what a file holds) is raised at once. What still fails names
    `url`."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return step()
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                said = " ".join(str(e).split())         # on one line, whatever the client's message is
                raise TransitFailure(f"{url}: {type(e).__name__}: {said} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


class _Stack:
    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)   # several ranges in one call, where there
        self._local: Path | None = None             # the whole file, where its host cannot be read by range
        self._window: tuple[int, bytes] = (0, b"")  # the bytes last read for the file's structure, and where
        self.access = "chunk"                       # a read costs the rows it covers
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
        self._stored = np.dtype(f"{self._order}{KINDS[self._kind[3]]}{self._kind[2] // 8}")   # as the file holds it
        self.dtype = self._stored.newbyteorder("=")                                           # the file's own type
        has = f"page 0 is {ny} x {nx} {self.dtype}, stored raw"

        texts = [self._values(field).split(b"\0")[0].decode("utf-8", "replace")
                 for field in tags.get(DESCRIPTION, []) if field[0] == 2]
        header = next((_pairs(text) for text in texts if text.startswith("ImageJ=")), None)
        if header is None:
            raise ValueError(f"{url}: no ImageJ header: {NAME} takes what the pages are from the description "
                             "ImageJ writes into page 0 (ImageJ=1.52p / images=502 / slices=502), and this file's "
                             f"says {texts[0][:200] if texts else None!r} ({has}). A tifffile shaped TIFF "
                             "({\"shape\": [z, y, x]}) is tiff-shaped-pages-i676's; an OME-TIFF and a plain "
                             "multi-page TIFF state their pages another way and are other readers'")
        self._npages, self._says = self._counted(header, has)
        self.axes = "zyx" if self._npages > 1 else "yx"
        self.shape: tuple[int, ...] = (self._npages, ny, nx) if self._npages > 1 else (ny, nx)
        spacing = self._calibration(tags, header)
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: spacing[axis] for axis in self.axes} if all(axis in spacing for axis in self.axes) else None)

        self._tables: list[tuple[int, np.ndarray]] = [self._strips(tags, 0)]   # per page: rows a strip, offsets
        self._second = self._next = following       # the second IFD, and the next to read; 0 behind the last
        frame = self._frame = ny * nx * self._stored.itemsize
        if self._npages * frame > self._size:
            raise ValueError(f"{url}: {self._says}, and {self._npages} pages of {frame} bytes ({has}) are more "
                             f"than the file's {self._size} bytes, which hold {self._size // frame} such pages at "
                             "most: the file is cut short, or the header is not this file's")
        # ImageJ gives a stack that no 32-bit offset reaches the end of one IFD and writes the pages one behind
        # the other from page 0's offset: such a file has no other IFD to read
        self._run = following == 0 and self._npages > 1
        if self._run:
            rps, offsets = self._tables[0]
            if len(offsets) > 1 and np.any(np.diff(offsets) != rps * nx * self._stored.itemsize):
                raise ValueError(f"{url}: {self._says}, the file has one IFD and page 0's strips do not follow "
                                 "each other: where the other pages lie is not stated")
            if int(offsets[0]) + self._npages * frame > self._size:
                raise ValueError(f"{url}: {self._says}, the file has one IFD, and {self._npages} pages of {frame} "
                                 f"bytes from offset {int(offsets[0])} pass the file's {self._size} bytes: it is "
                                 "cut short")
        elif self._npages == 1 and following:
            raise ValueError(f"{url}: {self._says}, one page, and the file has more (a second IFD at offset "
                             f"{following}; its {self._size} bytes hold {self._size // frame} such pages at most): "
                             "another series, or a header that is not the file's")
        # ImageJ and tifffile leave the IFDs of pages 1.. together behind every page's pixels, which is when what
        # follows the second IFD is too short to hold the other pages: they are read here, each compared with
        # page 0, and counted. IFDs that lie between the pages are walked only as far as a read needs, and are
        # counted by the read that names the last page.
        elif following and self._size - following < (self._npages - 1) * frame:
            self._page(self._npages - 1)
        self._window = (0, b"")         # nothing but the offsets is held between the open and a read

    # -- bytes

    def _measure(self) -> int:
        with self._io.open(self._url) as fh:
            return fh.seek(0, 2)

    def _stage(self) -> None:
        """Take the file whole: its host gives no size or ignores Range, so it cannot be read in part."""
        self._local = _retry(lambda: self._io.fetch(self._url), self._url)
        self._size = self._local.stat().st_size
        self.access = "file"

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

    def _at(self, offset: int, count: int) -> bytes:
        """`count` bytes of the file's structure at `offset`, from what was last read where that holds them."""
        if offset < 0 or offset + count > self._size:
            raise ValueError(f"{self._url}: the TIFF points at bytes {offset} to {offset + count} of a file of "
                             f"{self._size} bytes: it is cut short or not a TIFF")
        start, held = self._window
        if not (start <= offset and offset + count <= start + len(held)):
            start = offset
            held = self._get([(offset, min(self._size, offset + max(count, WINDOW)))])[0]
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
        if field[0] not in WHOLE:
            raise ValueError(f"{self._url}: tag {tag} has field type {field[0]}, not whole numbers")
        return np.frombuffer(self._values(field), self._order + WHOLE[field[0]]).astype(np.int64)

    def _what(self, tags: Tags, page: int) -> tuple[int, int, int, int]:
        """(rows, columns, bits, sample format) of a grey page of one sample a pixel, stored raw in strips, top
        row first. Raises ValueError, with what the page is, for any other."""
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
        compression, tiled = one(COMPRESSION), TILE_WIDTH in tags or TILE_OFFSETS in tags
        if compression != 1 or one(PREDICTOR) != 1 or one(FILL_ORDER) != 1 or tiled:
            stored = (f"compression {COMPRESSIONS.get(compression, compression)}, predictor {one(PREDICTOR)}"
                      + (", in tiles" if tiled else ""))
            raise ValueError(f"{url}: {pixels}, stored with {stored}: {NAME} reads pages stored raw in strips, "
                             "whose rows are byte ranges; a compressed page is not read by range")
        if one(ORIENTATION) != 1:
            raise ValueError(f"{url}: {pixels} with Orientation {one(ORIENTATION)}: {NAME} gives the rows as "
                             "stored, top row first")
        return ny, nx, bits, kind

    def _strips(self, tags: Tags, page: int) -> tuple[int, np.ndarray]:
        """(rows per strip, each strip's offset) of a page whose strips hold whole rows as they are, each of its
        full length: a row is then a byte range. Raises ValueError for any other."""
        ny, nx = self._kind[0], self._kind[1]
        per = self._whole(tags, ROWS_PER_STRIP)
        rps = ny if per is None or len(per) == 0 else max(1, min(int(per[0]), ny))
        offsets, counts = self._whole(tags, OFFSETS), self._whole(tags, BYTE_COUNTS)
        want = [(min(ny, top + rps) - top) * nx * self._stored.itemsize for top in range(0, ny, rps)]
        if offsets is None or len(offsets) != len(want):
            raise ValueError(f"{self._url}: page {page} has {0 if offsets is None else len(offsets)} strip "
                             f"offset(s) for {ny} rows in strips of {rps}: {len(want)} are needed")
        if counts is not None and counts.tolist() != want:
            raise ValueError(f"{self._url}: page {page}'s strips are not whole rows stored raw: their byte counts "
                             f"are {counts[:4].tolist()}..., and {rps} row(s) of {nx} {self.dtype} are {want[0]}")
        last = int(offsets.max()) + want[int(offsets.argmax())]
        if int(offsets.min()) < 8 or last > self._size:
            raise ValueError(f"{self._url}: page {page}'s strips lie at bytes {int(offsets.min())} to {last} of a "
                             f"file of {self._size} bytes: it is cut short")
        return rps, offsets

    def _counted(self, header: dict[str, str], has: str) -> tuple[int, str]:
        """The number of z planes an ImageJ header says the file's pages are, and the header in words. Raises
        ValueError for a header whose pages are not one stack of z planes."""

        def number(key: str) -> int:
            text = header.get(key, "1")
            if not text.isdigit() or int(text) < 1:
                raise ValueError(f"{self._url}: the ImageJ header says {key}={text!r}, not a count ({has})")
            return int(text)

        images, slices, frames, channels = (number(key) for key in ("images", "slices", "frames", "channels"))
        named = {key: header[key] for key in ("images", "slices", "frames", "channels") if key in header}
        says = "the ImageJ header says " + (", ".join(f"{k}={v}" for k, v in named.items()) or "nothing of pages")
        if frames != 1 or channels != 1 or slices != images:
            raise ValueError(f"{self._url}: {says} ({has}): {NAME} reads one stack of z planes, a header whose "
                             "images are its slices (images=502, slices=502) or that counts one image. Frames, "
                             f"channels and images counted under no name are {HYPERSTACKS}'s, which names the "
                             "axes of such a file")
        return images, says

    def _calibration(self, tags: Tags, header: dict[str, str]) -> dict[str, float]:
        """nm per pixel along x, y and z, each where the ImageJ calibration states it in a unit of length: the
        resolution tags count pixels per `unit`, and `spacing` is the distance of the slices in it."""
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

    def _page(self, k: int) -> tuple[int, np.ndarray]:
        """The strips of page k. The IFDs are walked as far as page k. A walk that finds something wrong (fewer
        or more pages than the header states, a page unlike page 0, an IFD that points outside the file) starts
        again from the second IFD with nothing kept of what it read, and what the last walk finds is the
        error."""
        if self._run:
            rps, offsets = self._tables[0]
            return rps, offsets + k * self._frame
        problem: ValueError | None = None
        for _ in range(WALKS):
            try:
                self._walk(k)
                return self._tables[k]
            except ValueError as e:
                problem = e
                del self._tables[1:]
                self._next, self._window = self._second, (0, b"")
        raise ValueError(f"{problem} (the same on the last of {WALKS} walks of the file's IFDs)") from problem

    def _walk(self, k: int) -> None:
        """Read IFDs until page k's is held. Each page must be a page like page 0, and the walk compares the
        number of pages with the one the header states when it gets to the last."""
        most = f"its {self._size} bytes hold {self._size // self._frame} such pages at most"
        while len(self._tables) <= k:
            page = len(self._tables)
            if self._next == 0:
                raise ValueError(f"{self._url}: {self._says}, {self._npages} pages, and the chain of IFDs ends "
                                 f"after {page} ({most})")
            tags, following = self._ifd(self._next, page)
            what = self._what(tags, page)
            if what != self._kind:
                raise ValueError(f"{self._url}: page {page} is {what[0]} x {what[1]} of {what[2]} bits, page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are not the planes "
                                 "of one stack")
            self._tables.append(self._strips(tags, page))
            self._next = following
            if len(self._tables) == self._npages and following:
                raise ValueError(f"{self._url}: {self._says}, {self._npages} pages, and the file has more (a "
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
        """Rows [lo, hi) of each page at `columns`, as (pages, rows, columns): the rows' own bytes, bytes that
        follow each other in a page as one span, the spans of BATCH bytes of pages asked for together."""
        nx, row = self.shape[-1], self.shape[-1] * self._stored.itemsize
        kept = np.empty((0, nx), self.dtype)[:, columns].shape[1:]
        out = np.empty((len(pages), hi - lo, *kept), self.dtype)
        step = max(1, BATCH // ((hi - lo) * row))
        for at in range(0, len(pages), step):
            spans: list[list[int]] = []
            ends: list[int] = []                    # per page, the number of spans up to its last
            for k in pages[at:at + step]:
                rps, offsets = self._page(k)
                mine = len(spans)
                for i in range(lo // rps, (hi - 1) // rps + 1):
                    top = i * rps
                    a, b = max(lo, top), min(hi, top + rps)
                    start, end = int(offsets[i]) + (a - top) * row, int(offsets[i]) + (b - top) * row
                    if len(spans) > mine and spans[-1][1] == start:
                        spans[-1][1] = end
                    else:
                        spans.append([start, end])
                ends.append(len(spans))
            bodies = self._get([(start, end) for start, end in spans])
            for j, end in enumerate(ends):
                data = b"".join(bodies[ends[j - 1] if j else 0:end])
                out[at + j] = np.frombuffer(data, self._stored).reshape(hi - lo, nx)[:, columns]
        return out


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


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one stack, and got {len(src.urls)} urls: each file is its own "
                         "array, and a label is given the url of its own file")
    url = src.urls[0]
    path = url.find("/", url.find("://") + 3)
    if path >= 0 and "::" in url[path:]:
        raise ValueError(f"{url}: {NAME} reads a file at a plain http url; a TIFF that is a zip member is "
                         f"{HYPERSTACKS}'s")
    return _Stack(io, url)
