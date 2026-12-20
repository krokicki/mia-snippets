"""One multi-page TIFF movie at an http URL as one array with a t axis (tyx): every page of the file is one
frame, in page order, read by range and never staged. Classic TIFF or BigTIFF, either byte order, grey pages
stored raw in strips. Two layouts are read, told apart by where the second and third IFD lie:

- the IFDs of pages 1.. lie together (an ImageJ stack: IFD 0 at the start, the pixels, the other IFDs at the
  end of the file). They are all read at open, in a few requests, and the pages are counted;
- each IFD lies beside its page's pixels, evenly spaced (what MATLAB-based pipelines write: strips, IFD, strip
  tables, strips, IFD, ...). The chain is not walked: the spacing gives the number of pages from the file's
  length, the IFD it puts last must be there and end the chain, and a read checks its frame's IFD before it
  uses it.

Frame i is page i, the i-th IFD of the chain. An ImageJ header must call the pages frames and count as many as
the file has, and where it labels them with times (`t:31/3020`) the labels must count up with the pages. A file
that says its pages are z planes or channels (ImageJ, OME-XML, a tifffile shape) is refused.
"""
import json
import re
import struct
from typing import Callable

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-movie-pages-range-i1509"
WINDOW = 1 << 16        # bytes asked for where a piece of the file's structure is not in what was last read
SCATTERED = 256         # such requests an open may make for IFDs that lie together before it gives up
LABEL_TIME = re.compile(r"(?:^|[\s;,])t:(\d+)/\d+")     # ImageJ's label of a page: 't:31/3020 - name'
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")          # the shaped description of tifffile before 2018
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}        # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
UNITS_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7, "m": 1e9}     # ImageJ's unit= of the calibration
WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, \
    ROWS_PER_STRIP, COUNTS, X_RESOLUTION, Y_RESOLUTION, SOFTWARE, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, \
    DEPTH, IJ_COUNTS, IJ_DATA = (256, 257, 258, 259, 262, 266, 270, 273, 274, 277, 278, 279, 282, 283, 305, 317,
                                 322, 324, 339, 32997, 50838, 50839)
DEFAULTS = {COMPRESSION: 1, PHOTOMETRIC: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1,
            DEPTH: 1}       # what a page is where the tag is absent
Tags = dict[int, list[tuple[int, int, bytes]]]      # an IFD's entries by tag: (field type, count, value field)
Table = tuple[int, np.ndarray]                      # a page's strips: rows per strip, each strip's offset


class _Movie:
    axes = "tyx"
    access = "chunk"        # a read costs the rows it covers, in the harness's blocks

    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)
        self._window: tuple[int, bytes] = (0, b"")      # the bytes last read for the file's structure, and where
        self._loads = 0                                 # how often that was asked for
        try:
            with io.open(url) as fh:
                self._size = fh.seek(0, 2)
        except NeedsFetch as e:
            raise ValueError(f"{url}: its host serves no byte ranges ({e}). {NAME} reads a movie by range and "
                             "never takes the file whole") from e
        head = self._at(0, 16) if self._size >= 16 else b""
        self._order = "<" if head[:2] == b"II" else ">"
        version = struct.unpack(self._order + "H", head[2:4])[0] if head[:2] in (b"II", b"MM") else 0
        if version == 42:
            self._big, first = False, struct.unpack(self._order + "I", head[4:8])[0]
        elif version == 43 and struct.unpack(self._order + "HH", head[4:8]) == (8, 0):
            self._big, first = True, struct.unpack(self._order + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{url}: not a TIFF: its {self._size} bytes start with {head[:8]!r}")

        tags, following, _ = self._ifd(first, 0)
        self._kind = self._what(tags, 0)
        ny, nx = self._kind[0], self._kind[1]
        self._stored = np.dtype(f"{self._order}{KINDS[self._kind[3]]}{self._kind[2] // 8}")    # as the file holds it
        self.dtype = self._stored.newbyteorder("=")
        self._frame = ny * nx * self._stored.itemsize
        has = f"page 0 is {ny} x {nx} {self.dtype}, stored raw"

        texts = self._text(tags, DESCRIPTION)
        imagej = next((_pairs(text) for text in texts if text.startswith("ImageJ=")), None)
        stated, says = self._imagej(imagej, has) if imagej is not None else self._plain(tags, texts, has)

        self._tables: dict[int, Table] = {0: self._strips(tags, 0)}
        self._first, self._spacing = following, 0       # IFD 1, and the distance of the IFDs behind it
        if following == 0:
            n = 1
        else:
            n = self._index(following, says)
        if stated is not None and stated != n:
            one = (" ImageJ keeps a stack that no 32-bit offset reaches the end of behind one IFD, and such a file "
                   f"is not read by {NAME}." if imagej is not None and n == 1 else "")
            raise ValueError(f"{url}: {says}, and the file has {n} page(s) ({has}): the description is not "
                             f"this file's, or the file is cut short.{one}")
        self.shape: tuple[int, ...] = (n, ny, nx)
        if imagej is not None:
            self._ordered(self._labels(tags), says)
        spacing = self._calibration(tags, imagej) if imagej is not None else {}
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: spacing[axis] for axis in "yx"} if "y" in spacing and "x" in spacing else None)

    # -- bytes

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes [start, end) of each span, all at once where `io` can."""
        try:
            if self._many is not None:
                bodies = self._many([(self._url, start, end) for start, end in spans])
            else:
                with self._io.open(self._url) as fh:
                    bodies = [_span(fh, start, end) for start, end in spans]
        except NeedsFetch as e:
            raise ValueError(f"{self._url}: its host serves no byte ranges ({e}). {NAME} reads a movie by range "
                             "and never takes the file whole") from e
        for (start, end), body in zip(spans, bodies):
            if body is None or len(body) != end - start:
                raise ValueError(f"{self._url}: {0 if body is None else len(body)} of the {end - start} bytes at "
                                 f"offset {start} came, of a file of {self._size} bytes")
        return bodies

    def _at(self, offset: int, count: int) -> bytes:
        """`count` bytes of the file's structure at `offset`, from what was last read where that holds them."""
        if offset < 0 or offset + count > self._size:
            raise ValueError(f"{self._url}: the TIFF points at bytes {offset} to {offset + count} of a file of "
                             f"{self._size} bytes: it is cut short or not a TIFF")
        start, held = self._window
        if not (start <= offset and offset + count <= start + len(held)):
            start = offset
            held = self._get([(offset, min(self._size, offset + max(count, WINDOW)))])[0]
            self._window, self._loads = (start, held), self._loads + 1
        return held[offset - start:offset - start + count]

    # -- structure

    def _ifd(self, offset: int, page: int) -> tuple[Tags, int, int]:
        """The entries of the IFD at `offset` by tag, the next IFD's offset and the IFD's own length."""
        o = self._order
        number, entry, pointer = ("Q", 20, "Q") if self._big else ("H", 12, "I")
        lead, tail, half = struct.calcsize(number), struct.calcsize(pointer), struct.calcsize(pointer)
        try:
            n = struct.unpack(o + number, self._at(offset, lead))[0]
            if not 1 <= n <= 4096:
                raise ValueError(f"{self._url}: {n} entries where an IFD should be, at offset {offset}")
            body = self._at(offset + lead, n * entry + tail)
        except ValueError as e:
            raise ValueError(f"{e} (the IFD of page {page})") from None
        tags: Tags = {}
        for i in range(n):
            field = body[i * entry:(i + 1) * entry]
            tag, kind = struct.unpack(o + "HH", field[:4])
            count = struct.unpack(o + pointer, field[4:4 + half])[0]
            tags.setdefault(tag, []).append((kind, count, field[4 + half:]))
        return tags, struct.unpack(o + pointer, body[n * entry:])[0], lead + n * entry + tail

    def _values(self, field: tuple[int, int, bytes]) -> bytes:
        """The bytes of a field's values: in the field itself when they fit, else where it points."""
        kind, count, value = field
        size = SIZES.get(kind, 1) * count
        if size <= len(value):
            return value[:size]
        return self._at(struct.unpack(self._order + ("Q" if self._big else "I"), value)[0], size)

    def _whole(self, tags: Tags, tag: int) -> np.ndarray | None:
        """The whole numbers of a tag; its default, or None, where the IFD has none."""
        if tag not in tags:
            return None if tag not in DEFAULTS else np.array([DEFAULTS[tag]], np.int64)
        field = tags[tag][0]
        if field[0] not in WHOLE:
            raise ValueError(f"{self._url}: tag {tag} has field type {field[0]}, not whole numbers")
        return np.frombuffer(self._values(field), self._order + WHOLE[field[0]]).astype(np.int64)

    def _text(self, tags: Tags, tag: int) -> list[str]:
        return [self._values(field).split(b"\0")[0].decode("utf-8", "replace")
                for field in tags.get(tag, []) if field[0] == 2]

    def _what(self, tags: Tags, page: int) -> tuple[int, ...]:
        """(rows, columns, bits, sample format) of a page of grey pixels stored raw in strips, top row first.
        Raises ValueError, with what the page is, for any other."""
        url = self._url

        def one(tag: int) -> int:
            values = self._whole(tags, tag)
            return -1 if values is None or len(values) == 0 else int(values[0])

        ny, nx, bits, kind, samples = one(LENGTH), one(WIDTH), one(BITS), one(FORMAT), one(SAMPLES)
        if ny < 1 or nx < 1:
            raise ValueError(f"{url}: page {page} states no size (ImageLength {ny}, ImageWidth {nx})")
        pixels = f"page {page} is {ny} x {nx}, {samples} sample(s) of {bits} bits (SampleFormat {kind})"
        # a colour table beside grey pixels (a display LUT under MINISBLACK) changes no value; pixels that are
        # indices into one (PALETTE) or colours are not grey values
        if samples != 1 or one(DEPTH) != 1 or one(PHOTOMETRIC) not in (0, 1):
            photometric = PHOTOMETRICS.get(one(PHOTOMETRIC), one(PHOTOMETRIC))
            raise ValueError(f"{url}: {pixels}, photometric {photometric}, depth {one(DEPTH)}: {NAME} reads grey "
                             "pages of y x pixels, one sample each")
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

    def _strips(self, tags: Tags, page: int) -> Table:
        """(rows per strip, each strip's offset) of a page whose strips hold whole rows as they are: a row is
        then a byte range. A last strip may be longer than its rows (padded to the others' length, as libtiff
        writes it for MATLAB); the rows are its first bytes. Raises ValueError for any other."""
        ny, nx = self._kind[0], self._kind[1]
        per = self._whole(tags, ROWS_PER_STRIP)
        rps = ny if per is None or len(per) == 0 else max(1, min(int(per[0]), ny))
        offsets, counts = self._whole(tags, OFFSETS), self._whole(tags, COUNTS)
        want = np.array([(min(ny, top + rps) - top) * nx * self._stored.itemsize for top in range(0, ny, rps)])
        if offsets is None or len(offsets) != len(want):
            raise ValueError(f"{self._url}: page {page} has {0 if offsets is None else len(offsets)} strip "
                             f"offset(s) for {ny} rows in strips of {rps}: {len(want)} are needed")
        if counts is not None and (len(counts) != len(want) or np.any(counts < want)
                                   or np.any(counts[:-1] != want[:-1])):
            raise ValueError(f"{self._url}: page {page}'s strips are not whole rows stored raw: their byte counts "
                             f"are {counts[:4].tolist()}..., and {rps} row(s) of {nx} {self.dtype} are {want[0]}")
        last = int(np.max(offsets + want))
        if int(offsets.min()) < 8 or last > self._size:
            raise ValueError(f"{self._url}: page {page}'s strips lie at bytes {int(offsets.min())} to {last} of a "
                             f"file of {self._size} bytes: it is cut short")
        return rps, offsets

    def _like(self, tags: Tags, page: int) -> Table:
        """The strips of a page behind page 0, which must be a page like it."""
        what = self._what(tags, page)
        if what != self._kind:
            raise ValueError(f"{self._url}: page {page} is {what[0]} x {what[1]} of {what[2]} bits (SampleFormat "
                             f"{what[3]}), page 0 {self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are "
                             "not the frames of one movie")
        return self._strips(tags, page)

    def _index(self, second: int, says: str) -> int:
        """The number of pages of a file whose page 0 names a next IFD, at `second`. IFDs that lie together are
        all read here; of IFDs that lie beside their pages, evenly spaced, the second, the third and the one
        the spacing puts last."""
        url = self._url
        tags, third, length = self._ifd(second, 1)
        self._tables[1] = self._like(tags, 1)
        if third == 0:
            return 2
        step = third - second
        if 0 < step < self._frame:      # too near for a page to lie between: the IFDs lie together
            self._loads, offset, page = 0, third, 2
            while offset:
                tags, following, _ = self._ifd(offset, page)
                self._tables[page] = self._like(tags, page)
                if (following and following <= offset) or self._loads > SCATTERED:
                    raise ValueError(f"{url}: the IFDs of pages 1 and 2 lie together, {step} bytes apart at "
                                     f"offset {second}, and those behind them do not (page {page}'s is at "
                                     f"{offset}, the next at {following}): {NAME} reads IFDs that lie together "
                                     "in the order of the pages, or beside their pages evenly spaced")
                offset, page = following, page + 1
            return page
        if step < self._frame:
            raise ValueError(f"{url}: page 1's IFD is at offset {second} and page 2's before it, at {third}: "
                             f"{NAME} reads IFDs that lie in the order of the pages")
        # an IFD beside each page: page k's is `step` behind page k - 1's, and the last one is the last that the
        # file has room for. That one is read: it must be a page like page 0 and end the chain
        n = 2 + (self._size - second - length) // step
        self._spacing = step
        irregular = (f"{url}: the IFDs of pages 1 and 2 are {step} bytes apart (offsets {second} and {third}), "
                     f"which puts {n} pages into the file's {self._size} bytes, ")
        fix = (f". {NAME} reads a file whose IFDs are evenly spaced or lie together, and does not walk a chain of "
               "IFDs that are neither (a request per page); such a file is another reader's, staged whole")
        if n < 3:
            raise ValueError(irregular + "fewer than the chain names" + fix)
        try:
            for page in sorted({2, n - 1}):
                self._spaced(page, n)
        except ValueError as e:
            raise ValueError(irregular + f"and the file does not bear that out: {e}{fix}") from None
        return n

    def _spaced(self, page: int, n: int) -> Table:
        """The strips of page 1.. of a file whose IFDs are evenly spaced, from the IFD where the spacing puts
        it, which must be a page like page 0 and name the next IFD one spacing on, or none as the last."""
        offset = self._first + (page - 1) * self._spacing
        tags, following, _ = self._ifd(offset, page)
        table = self._like(tags, page)
        expected = 0 if page == n - 1 else offset + self._spacing
        if following != expected:
            raise ValueError(f"{self._url}: the IFD at offset {offset}, page {page} of {n} by the spacing of "
                             f"{self._spacing} bytes, names the next IFD at {following}, not at {expected}: the "
                             "pages are not evenly spaced")
        self._tables[page] = table
        return table

    # -- what the file says its pages are

    def _imagej(self, header: dict[str, str], has: str) -> tuple[int, str]:
        """The number of frames an ImageJ header states, and the header in words. Raises ValueError for a
        header whose pages are not only frames."""

        def number(key: str) -> int:
            text = header.get(key, "1")
            if not text.isdigit() or int(text) < 1:
                raise ValueError(f"{self._url}: the ImageJ header says {key}={text!r}, not a count ({has})")
            return int(text)

        frames, slices, channels, images = number("frames"), number("slices"), number("channels"), number("images")
        named = {key: header[key] for key in ("images", "frames", "slices", "channels") if key in header}
        says = "the ImageJ header says " + (", ".join(f"{k}={v}" for k, v in named.items()) or "nothing of pages")
        if slices > 1 or channels > 1:
            raise ValueError(f"{self._url}: {says}: its pages are z planes or channels, not the frames of a movie "
                             f"alone ({has}). {NAME} reads a file whose pages are frames (tyx) and has no param "
                             "that renames them")
        if frames > 1 and frames != images:
            raise ValueError(f"{self._url}: {says}: frames is not the number of images ({has}): the header does "
                             "not say what the pages are")
        return images, says

    def _plain(self, tags: Tags, texts: list[str], has: str) -> tuple[int | None, str]:
        """What a file without an ImageJ header says of its pages: the number of them where a tifffile shape
        states it, and the description in words. Raises ValueError for one that names other axes than time."""
        ny, nx = self._kind[0], self._kind[1]
        refuse = (f"{NAME} reads a file whose pages are the frames of a movie (tyx) and has no param that renames "
                  f"them ({has})")
        for text in texts:
            if "<OME" in text[:2000]:
                raise ValueError(f"{self._url}: page 0's description is OME-XML, which states the file's axes and "
                                 f"which pages belong to them: an OME-TIFF is another reader's. {refuse}")
            meta, shape = None, None
            if text.startswith("{") and '"shape"' in text:
                try:
                    meta = json.loads(text)
                except ValueError:
                    meta = None
                shape = meta.get("shape") if isinstance(meta, dict) else None
            elif old := OLD_SHAPE.match(text):
                shape = [int(n) for n in old[1].replace(" ", "").split(",") if n]
            if isinstance(shape, list) and all(isinstance(n, int) and not isinstance(n, bool) for n in shape):
                named = meta.get("axes") if isinstance(meta, dict) else None
                says = f"the shaped description states shape {shape}" + (f", axes {named!r}" if named else "")
                lead = shape[:-2]
                if tuple(shape[-2:]) != (ny, nx) or len(lead) > 1 or (
                        isinstance(named, str) and len(named) == len(shape) and named[:-2].upper() not in
                        ("", "T", "I", "Q")):
                    raise ValueError(f"{self._url}: {says}: not frames of y x pixels alone. {refuse}")
                return (lead[0] if lead else 1), says
        software = (self._text(tags, SOFTWARE) or [None])[0]
        return None, f"the file says nothing of its pages (description {(texts or [None])[0]!r:.120}, software " \
                     f"{software!r:.80})"

    def _labels(self, tags: Tags) -> list[str]:
        """The page labels of ImageJ's metadata (tags 50838 and 50839), [] where the file has none."""
        counts = self._whole(tags, IJ_COUNTS)
        if counts is None or len(counts) == 0 or IJ_DATA not in tags:
            return []
        data = self._values(tags[IJ_DATA][0])
        size = int(counts[0])       # of the header: a magic number, then (type, count) for each kind of entry
        if data[:4] not in (b"IJIJ", b"JIJI") or not 12 <= size <= len(data):
            return []
        labels: list[str] = []
        at, entry = size, 1
        for i in range((size - 4) // 8):
            kind, n = struct.unpack(self._order + "4sI", data[4 + 8 * i:12 + 8 * i])
            for _ in range(n):
                if entry >= len(counts):
                    return labels
                end = at + int(counts[entry])
                if kind in (b"labl", b"lbal"):      # the four letters as a number in the file's byte order
                    labels.append(data[at:end].decode("utf-16-be" if self._order == ">" else "utf-16-le", "replace"))
                at, entry = end, entry + 1
        return labels

    def _ordered(self, labels: list[str], says: str) -> None:
        """Where ImageJ labels every page with its time ('t:31/3020 - ...'), the times must count up with the
        pages. Raises ValueError otherwise: the page order is then not the order the frames were taken in."""
        found = [LABEL_TIME.search(label) for label in labels]
        if len(labels) != self.shape[0] or not all(found):
            return
        times = [int(match[1]) for match in found]
        for page in range(1, len(times)):
            if times[page] <= times[page - 1]:
                raise ValueError(f"{self._url}: {says}, and the page labels do not count the times up with the "
                                 f"pages: page {page - 1} is labelled {labels[page - 1]!r:.60} and page {page} "
                                 f"{labels[page]!r:.60}. The page order is not shown to be the order the frames "
                                 "were taken in")

    def _calibration(self, tags: Tags, header: dict[str, str]) -> dict[str, float]:
        """nm per pixel along x and y, each where the ImageJ calibration states it: the resolution tags count
        pixels per `unit`."""
        scale = UNITS_NM.get(header.get("unit", "").strip().lower())
        found: dict[str, float] = {}
        if scale is None:
            return found
        for axis, tag in (("x", X_RESOLUTION), ("y", Y_RESOLUTION)):
            if tag in tags and tags[tag][0][0] == 5 and tags[tag][0][1] == 1:
                pixels, per = struct.unpack(self._order + "II", self._values(tags[tag][0]))
                if pixels > 0 and per > 0:
                    found[axis] = scale * per / pixels
        return found

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n, ny, nx = self.shape
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._url}: region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        t = region.get("t")
        if isinstance(t, bool) or not isinstance(t, (int, np.integer)):
            raise ValueError(f"{self._url}: a read names one frame: region['t'] is an index from 0 to {n - 1}, "
                             f"and it is {t!r}")
        if not -n <= t < n:
            raise IndexError(f"{self._url}: frame {t} of a movie of {n} frames (0 to {n - 1})")
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(rows) == 0:
            block = np.empty((0, nx), self.dtype)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            block = self._rows(int(t) % n, lo, hi)
            if rows.step != 1:
                block = block[np.arange(rows.start, rows.stop, rows.step) - lo]
        block = block[:, x]
        return np.array(block if isinstance(y, slice) else block[0])     # its own memory, 0-d for one pixel

    def _page(self, page: int) -> Table:
        if page in self._tables:
            return self._tables[page]
        return self._spaced(page, self.shape[0])

    def _rows(self, page: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of a page, full width: the rows' own bytes, those that follow each other in the file
        as one span, asked for together."""
        nx, row = self.shape[-1], self.shape[-1] * self._stored.itemsize
        rps, offsets = self._page(page)
        spans: list[list[int]] = []
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top = i * rps
            a, b = max(lo, top), min(hi, top + rps)
            start, end = int(offsets[i]) + (a - top) * row, int(offsets[i]) + (b - top) * row
            if spans and spans[-1][1] == start:
                spans[-1][1] = end
            else:
                spans.append([start, end])
        data = b"".join(self._get([(start, end) for start, end in spans]))
        return np.frombuffer(data, self._stored).reshape(hi - lo, nx).astype(self.dtype)


def _span(fh, start: int, end: int) -> bytes:
    fh.seek(start)
    data = b""
    while len(data) < end - start:
        more = fh.read(end - start - len(data))
        if not more:
            break
        data += more
    return data


def _pairs(text: str) -> dict[str, str]:
    """The key=value lines of an ImageJ description."""
    return {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in text.splitlines())
            if key.strip()}


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one movie, and got {len(src.urls)} urls: {list(src.urls)}. Each "
                         "movie is an array of its own, bound as a raw of its own")
    if "::" in src.urls[0].split("://", 1)[-1]:
        raise ValueError(f"{src.urls[0]}: {NAME} reads a TIFF at a plain url, by range; a zip member or a glob "
                         "is another reader's")
    return _Movie(io, src.urls[0])
