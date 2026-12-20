"""One plain multi-page TIFF at an http URL whose pages are the frames of a movie, each page with its own IFD
beside its pixels (a MetaMorph stream: pixels, IFD, 8 kB of XML, pixels, IFD, ...), as one array with a t axis
(tyx), every frame in it. The pages are uncompressed grey strips, so a row is a byte range.

Frame i is page i of the file: the i-th IFD of the chain, which is the i-th page in the file. Nothing is sorted
and nothing is taken from a name.

Such a file has no table of its pages: each IFD points at the next, and they lie 2 MiB apart, so a walk is a
request a page. The walk is not made. Opening reads the header, the first IFD and the end of the file: the
first IFD gives the page and where the second IFD is, the last IFD is found at the end of the file by the bytes
every IFD of the file begins with, and the pages between are counted by the distance. A read finds its page's
IFD the same way, near where the distance puts it, and takes the offsets of the rows from that IFD. The file is
never staged, whatever its size.
"""
import re
import struct
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-pages-movie-i1306"
WINDOW = 1 << 16                          # bytes asked for where a part of the file's structure is not held
NEAR = 1 << 16                            # how far from where the distances put it an IFD is looked for first
JOIN = 2 << 20                            # rows and their IFD are one request when no more than this lies between
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}          # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
# what a page is, by tag: its default where the tag may be absent
WIDTH, LENGTH, BITS, COMPRESSION, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, ROWS_PER_STRIP, COUNTS, \
    SOFTWARE, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, DEPTH = (
        256, 257, 258, 259, 266, 270, 273, 274, 277, 278, 279, 305, 317, 322, 324, 339, 32997)
DEFAULTS = {COMPRESSION: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1, DEPTH: 1}
# MetaMorph's plane description: <prop id="spatial-calibration-x" type="float" value="0.400933"/>
PROP = re.compile(r'<prop\s+id="([^"]*)"\s+type="[^"]*"\s+value="([^"]*)"\s*/>')
UNITS_NM = {"nm": 1.0, "nanometer": 1.0, "nanometers": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3,
            "microns": 1e3, "micrometer": 1e3, "micrometers": 1e3, "mm": 1e6, "cm": 1e7}
IMAGEJ = re.compile(r"^(channels|slices|frames)=(\d+)\s*$", re.M)

Tags = dict[int, list[tuple[int, int, bytes]]]
Table = tuple[int, np.ndarray]            # a page's strips: rows a strip, each strip's offset


class _Movie:
    axes = "tyx"

    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)
        self._local: Path | None = None             # the whole file, for a host that cannot be read by range
        self._held: list[tuple[int, bytes]] = []    # the parts of the file one open or one read has asked for
        self.access = "chunk"                       # a read costs the rows it covers and their page's IFD
        try:
            self._size = self._length()
        except NeedsFetch:      # no size: nothing is known before the whole file
            self._stage()
        head = self._at(0, 16) if self._size >= 16 else b""
        if head[:2] not in (b"II", b"MM"):
            raise ValueError(f"{url}: not a TIFF: it starts with {head[:8]!r}")
        self._order = "<" if head[:2] == b"II" else ">"
        version = struct.unpack(self._order + "H", head[2:4])[0]
        if version == 42:
            self._big, first = False, struct.unpack(self._order + "I", head[4:8])[0]
        elif version == 43 and struct.unpack(self._order + "HH", head[4:8]) == (8, 0):
            self._big, first = True, struct.unpack(self._order + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{url}: not a TIFF: it starts with {head[:8]!r}")

        tags, following = self._ifd(first, 0)
        self._kind = self._what(tags, 0)
        ny, nx = self._kind[0], self._kind[1]
        self._stored = np.dtype(f"{self._order}{KINDS[self._kind[3]]}{self._kind[2] // 8}")   # as the file holds it
        self.dtype = self._stored.newbyteorder("=")                                           # the file's own
        page = ny * nx * self._stored.itemsize
        texts = self._text(tags, DESCRIPTION)
        self._frames_only(texts, f"page 0 is {ny} x {nx} {self.dtype}")
        table = self._strips(tags, 0)
        self._signature = self._begins(first)       # what every IFD of the file begins with
        self._extent = self._ends(first, tags) - first          # an IFD and what it points at, but the pixels
        self._lead = int(table[1].min()) - first    # where a page's pixels begin, against its IFD: a first guess
        self._known: dict[int, int] = {0: first}    # page -> its IFD's offset, as far as the file has said
        self._tables: dict[int, Table] = {0: table}
        self._stride = 0
        n = 1
        if following:
            # the pages lie one behind the other, each with its IFD: the second IFD is one page and its
            # metadata behind the first. IFDs that lie together (tifffile, ImageJ) are another reader's.
            self._stride = following - first
            if not page <= self._stride < 2 * page:
                raise ValueError(
                    f"{url}: the first IFD is at {first} and the second at {following}, {self._stride} bytes on, "
                    f"and a page is {page} bytes ({ny} x {nx} {self.dtype}): the IFDs do not lie one a page, "
                    f"each beside its pixels, which is the file {NAME} reads without walking them. A file that "
                    "keeps its IFDs together (tifffile's shaped stacks, ImageJ) states its pages another way "
                    "and is another reader's (tiff-shaped-movie-i1219)")
            start = min(first, first + self._lead)                      # where page 0 and its IFD begin
            last, tags_last, after, table_last = self._find(self._size - self._stride + first - start, "the last")
            n = 1 + round((last - first) / self._stride)
            off = (last - first) - (n - 1) * self._stride
            if after or n < 2 or abs(off) > self._stride // 4:
                points = f"points on to {after}" if after else "is the last of the chain"
                raise ValueError(
                    f"{url}: the IFD nearest the end of the file is at {last} and {points}, in a file of "
                    f"{self._size} bytes whose first two IFDs lie {self._stride} bytes apart "
                    f"({(last - first) / self._stride:.3f} such distances from the first to that one): the file "
                    "is cut short, or its pages are not "
                    f"laid out alike, and {NAME} cannot count them without walking {self._size // self._stride} IFDs")
            self._known[1] = following
            if self._known.setdefault(n - 1, last) != last:
                raise ValueError(f"{url}: the first IFD points on to {following} and the last IFD is at {last}, "
                                 "which the distance makes the second: the pages are not laid out alike")
            self._tables[n - 1] = table_last
        self.shape: tuple[int, ...] = (n, ny, nx)
        self.voxel_size_nm = _calibration(texts)
        self._held = []                 # nothing is held between the open and a read: a binding opens many files

    # -- bytes

    def _length(self) -> int:
        with self._io.open(self._url) as fh:
            return fh.seek(0, 2)

    def _stage(self) -> None:
        """Take the file whole: its host gives no size or ignores Range."""
        self._local = self._io.fetch(self._url)
        self._size = self._local.stat().st_size
        self.access = "file"

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes [start, end) of each span, all at once where `io` can."""
        try:
            if self._local is None and self._many is not None:
                bodies = self._many([(self._url, start, end) for start, end in spans])
            elif self._local is None:
                with self._io.open(self._url) as fh:
                    bodies = [_span(fh, start, end) for start, end in spans]
            else:
                bodies = None
        except NeedsFetch:      # a host that ignores Range: the first request says so, which is the open's
            self._stage()
            bodies = None
        if bodies is None:
            with open(self._local, "rb") as fh:
                bodies = [_span(fh, start, end) for start, end in spans]
        for (start, end), body in zip(spans, bodies):
            if body is None or len(body) != end - start:
                raise ValueError(f"{self._url}: {0 if body is None else len(body)} of the {end - start} bytes at "
                                 f"offset {start} came, of a file of {self._size} bytes")
        return bodies

    def _bytes(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes of each span: from what this open or read holds, and the others asked for together."""
        found: list[bytes | None] = []
        for start, end in spans:
            piece = next(((at, held) for at, held in self._held if at <= start and end <= at + len(held)), None)
            found.append(None if piece is None else piece[1][start - piece[0]:end - piece[0]])
        missing = [span for span, body in zip(spans, found) if body is None]
        if missing:
            bodies = iter(self._get(missing))
            for i, (span, body) in enumerate(zip(spans, found)):
                if body is None:
                    found[i] = next(bodies)
                    self._held.append((span[0], found[i]))
        return found

    def _at(self, offset: int, count: int) -> bytes:
        """`count` bytes of the file's structure at `offset`, from what is held where that has them."""
        if offset < 0 or count < 0 or offset + count > self._size:
            raise ValueError(f"{self._url}: the TIFF points at bytes {offset} to {offset + count} of a file of "
                             f"{self._size} bytes: it is cut short or not a TIFF")
        for at, held in self._held:
            if at <= offset and offset + count <= at + len(held):
                return held[offset - at:offset - at + count]
        return self._bytes([(offset, min(self._size, offset + max(count, WINDOW)))])[0][:count]

    # -- structure

    def _layout(self) -> tuple[str, int, str]:
        """How an IFD is written: the letter of its count, the bytes of an entry, the letter of an offset."""
        return ("Q", 20, "Q") if self._big else ("H", 12, "I")

    def _ifd(self, offset: int, page: object) -> tuple[Tags, int]:
        """The entries of the IFD at `offset` by tag, each (type, count, the value field), and the next IFD's
        offset. A tag may come twice (two descriptions)."""
        o, (count_fmt, entry, offset_fmt) = self._order, self._layout()
        try:
            n = struct.unpack(o + count_fmt, self._at(offset, struct.calcsize(count_fmt)))[0]
            if n > 4096:
                raise ValueError(f"{self._url}: {n} entries at offset {offset}: not an IFD")
            body = self._at(offset + struct.calcsize(count_fmt), n * entry + struct.calcsize(offset_fmt))
        except ValueError as e:
            raise ValueError(f"{e} (the IFD of page {page})") from None
        tags: Tags = {}
        for i in range(n):
            tag, kind = struct.unpack(o + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(o + count_fmt.replace("H", "I"), body[i * entry + 4:i * entry + entry // 2 + 2])[0]
            tags.setdefault(tag, []).append((kind, count, body[i * entry + entry // 2 + 2:(i + 1) * entry]))
        return tags, struct.unpack(o + offset_fmt, body[n * entry:])[0]

    def _begins(self, offset: int) -> bytes:
        """The bytes the IFD at `offset` begins with and every IFD of pages like its page does: its count and
        the entries before the first that says where something lies (the size, the bits, the compression)."""
        count_fmt, entry, _ = self._layout()
        head = struct.calcsize(count_fmt)
        n = struct.unpack(self._order + count_fmt, self._at(offset, head))[0]
        body, alike = self._at(offset + head, n * entry), 0
        for i in range(n):
            tag, kind = struct.unpack(self._order + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(self._order + count_fmt.replace("H", "I"),
                                  body[i * entry + 4:i * entry + entry // 2 + 2])[0]
            if tag >= DESCRIPTION or SIZES.get(kind, 1) * count > entry // 2 - 2:
                break
            alike = i + 1
        if alike < 2:
            raise ValueError(f"{self._url}: the first IFD begins with {body[:2 * entry]!r}: fewer than two "
                             f"entries that every page shares, and {NAME} finds the other IFDs by them")
        return self._at(offset, head + alike * entry)

    def _outside(self, field: tuple[int, int, bytes]) -> tuple[int, int] | None:
        """Where a field's values lie, when not in the field itself: (offset, bytes)."""
        kind, count, value = field
        size = SIZES.get(kind, 1) * count
        if size <= len(value):
            return None
        return struct.unpack(self._order + ("Q" if self._big else "I"), value)[0], size

    def _values(self, field: tuple[int, int, bytes]) -> bytes:
        """The bytes of a field's values: in the field itself when they fit, else where it points."""
        outside = self._outside(field)
        return field[2][:SIZES.get(field[0], 1) * field[1]] if outside is None else self._at(*outside)

    def _ends(self, offset: int, tags: Tags) -> int:
        """Where the IFD at `offset` and the values it points at end: the pixels are not among them."""
        count_fmt, entry, offset_fmt = self._layout()
        end = offset + struct.calcsize(count_fmt) + sum(map(len, tags.values())) * entry + struct.calcsize(offset_fmt)
        for fields in tags.values():
            for field in fields:
                if (outside := self._outside(field)) is not None:
                    end = max(end, sum(outside))
        return end

    def _whole(self, tags: Tags, tag: int) -> np.ndarray | None:
        """The whole numbers of a tag; None where the IFD has none."""
        if tag not in tags:
            return None if tag not in DEFAULTS else np.array([DEFAULTS[tag]], np.int64)
        field = tags[tag][0]
        if field[0] not in WHOLE:
            raise ValueError(f"{self._url}: tag {tag} has field type {field[0]}, not whole numbers")
        return np.frombuffer(self._values(field), self._order + WHOLE[field[0]]).astype(np.int64)

    def _text(self, tags: Tags, tag: int) -> list[str]:
        texts = []
        for field in tags.get(tag, []):
            if field[0] == 2:
                raw = self._values(field).split(b"\0")[0]
                try:
                    texts.append(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    texts.append(raw.decode("latin-1"))
        return texts

    def _what(self, tags: Tags, page: object) -> tuple[int, ...]:
        """(rows, columns, bits, sample format) of a page of grey pixels stored raw, top row first. Raises
        ValueError, with what the page is, for any other."""
        url = self._url

        def one(tag: int) -> int:
            values = self._whole(tags, tag)
            return -1 if values is None or len(values) == 0 else int(values[0])

        ny, nx, bits, kind, samples = one(LENGTH), one(WIDTH), one(BITS), one(FORMAT), one(SAMPLES)
        if ny < 1 or nx < 1:
            raise ValueError(f"{url}: page {page} states no size (ImageLength {ny}, ImageWidth {nx})")
        pixels = f"page {page} is {ny} x {nx}, {samples} sample(s) of {bits} bits (SampleFormat {kind})"
        if samples != 1 or one(DEPTH) != 1:
            raise ValueError(f"{url}: {pixels}, depth {one(DEPTH)}: {NAME} reads grey pages of y x pixels, one "
                             "sample each")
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

    def _strips(self, tags: Tags, page: object) -> Table:
        """(rows per strip, each strip's offset) of a page whose strips hold whole rows as they are, each of its
        full length: a row is then a byte range. Raises ValueError for any other."""
        ny, nx = self._kind[0], self._kind[1]
        per = self._whole(tags, ROWS_PER_STRIP)
        rps = ny if per is None or len(per) == 0 else max(1, min(int(per[0]), ny))
        offsets, counts = self._whole(tags, OFFSETS), self._whole(tags, COUNTS)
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

    def _frames_only(self, texts: list[str], has: str) -> None:
        """Refuse a file that itself says its pages are something other than the frames of one movie."""
        for text in texts:
            if "<OME" in text[:2048]:
                raise ValueError(f"{self._url}: an OME-TIFF ({has}): its OME-XML states what each page is, and "
                                 f"{NAME} reads a plain multi-page TIFF, whose pages the record says are frames")
            if text.startswith("ImageJ="):
                said = {key: int(n) for key, n in IMAGEJ.findall(text)}
                if said.get("channels", 1) > 1 or said.get("slices", 1) > 1:
                    raise ValueError(f"{self._url}: an ImageJ stack that states channels={said.get('channels', 1)}, "
                                     f"slices={said.get('slices', 1)}, frames={said.get('frames', 1)} ({has}): its "
                                     f"pages are not only frames, and {NAME} presents every page as one frame")

    def _find(self, expected: int, page: object) -> tuple[int, Tags, int, Table]:
        """The IFD of a page like page 0 that lies nearest `expected`, where the distances between the IFDs put
        it: (offset, entries, the next IFD's offset, strips). It is found by the bytes every IFD of the file
        begins with, and must then read as an IFD of such a page whose strips lie in the file. Looked for within
        NEAR first, then as far as half the distance to the next IFD."""
        tried = 0
        for reach in dict.fromkeys((min(NEAR, self._stride // 2), self._stride // 2)):
            lo = max(0, min(expected, self._size) - reach)
            hi = min(self._size, max(expected, 0) + reach + self._extent)
            if hi - lo < len(self._signature):
                continue
            data = self._bytes([(lo, hi)])[0]
            at, places = data.find(self._signature), []
            while at >= 0:
                places.append(lo + at)
                at = data.find(self._signature, at + 1)
            tried = reach
            for place in sorted(places, key=lambda p: abs(p - expected)):
                try:
                    tags, following = self._ifd(place, page)
                    if self._what(tags, page) == self._kind:
                        return place, tags, following, self._strips(tags, page)
                except ValueError:
                    continue
        raise ValueError(
            f"{self._url}: no IFD of a page like page 0 within {tried} bytes of offset {expected}, where "
            f"{page if isinstance(page, str) else f'page {page}'}'s is expected of a file of {self._size} bytes "
            f"whose first two IFDs lie {self._stride} bytes apart: the pages are not laid out alike, or the file "
            f"is cut short, and {NAME} does not walk the IFDs of every page to find one")

    def _expected(self, k: int) -> tuple[int, bool]:
        """Where page k's IFD is: (offset, whether the file has said so). Otherwise it is put between the
        nearest two IFDs whose places the file has given, by the pages that lie between them."""
        if k in self._known:
            return self._known[k], True
        below = max(i for i in self._known if 0 < i < k)     # not page 0: its metadata are longer
        above = min(i for i in self._known if i > k)
        a, b = self._known[below], self._known[above]
        return a + round((k - below) * (b - a) / (above - below)), False

    def _page(self, k: int) -> Table:
        """The strips of page k, from its own IFD, which must describe a page like page 0."""
        if k in self._tables:
            return self._tables[k]
        expected, said = self._expected(k)
        if said:
            tags, following = self._ifd(expected, k)
            what = self._what(tags, k)
            if what != self._kind:
                raise ValueError(f"{self._url}: page {k} is {what[0]} x {what[1]} of {what[2]} bits, page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are not frames of "
                                 "one movie")
            place, table = expected, self._strips(tags, k)
        else:
            place, tags, following, table = self._find(expected, k)
        n = self.shape[0]
        if (following == 0) != (k == n - 1) or (following and following <= place):
            points = f"points on to {following}" if following else "is the last of the chain"
            raise ValueError(f"{self._url}: the IFD of page {k} of {n}, at {place}, {points}: the pages were "
                             "counted wrong, which is when they are not laid out alike")
        self._known[k] = place
        if following:
            self._known.setdefault(k + 1, following)
        self._tables[k] = table
        return table

    # -- pixels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        try:
            return self._read(region)
        finally:
            self._held = []

    def _read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = set(region) - set(self.axes)
        if unknown:
            raise ValueError(f"{self._url}: region names {sorted(unknown)}, the array's axes are {self.axes!r}")
        n, ny, nx = self.shape
        t, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        frames = range(n)[t] if isinstance(t, slice) else [range(n)[t]]
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        if len(frames) == 0 or len(rows) == 0:
            block = np.empty((len(frames), len(rows), nx), self.dtype)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            block = np.stack([self._rows(k, lo, hi) for k in frames])
            if rows.step != 1:
                block = block[:, np.arange(rows.start, rows.stop, rows.step) - lo]
        block = block[:, :, x]
        if not isinstance(y, slice):
            block = block[:, 0]
        return block if isinstance(t, slice) else block[0]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of page k, full width: the rows' own bytes, at the offsets the page's IFD gives."""
        nx, row = self.shape[-1], self.shape[-1] * self._stored.itemsize
        if k not in self._tables and self._local is None:
            # one request for the IFD and for the rows where the IFD is expected to put them, when they lie
            # near each other; the offsets are then the IFD's, and rows that lie elsewhere are asked for again
            expected, said = self._expected(k)
            slack = 0 if said else min(NEAR, self._stride // 2)
            parts = [(expected + self._lead + lo * row - slack, expected + self._lead + hi * row + slack),
                     (expected - slack, expected + slack + self._extent)]
            parts = sorted((max(0, a), min(self._size, b)) for a, b in parts)
            if parts[1][0] - parts[0][1] <= JOIN:
                parts = [(parts[0][0], max(parts[0][1], parts[1][1]))]
            self._bytes([(a, b) for a, b in parts if b > a])
        rps, offsets = self._page(k)
        spans: list[list[int]] = []
        for i in range(lo // rps, (hi - 1) // rps + 1):
            top = i * rps
            a, b = max(lo, top), min(hi, top + rps)
            start, end = int(offsets[i]) + (a - top) * row, int(offsets[i]) + (b - top) * row
            if spans and spans[-1][1] == start:
                spans[-1][1] = end
            else:
                spans.append([start, end])
        data = b"".join(self._bytes([(start, end) for start, end in spans]))
        return np.frombuffer(data, self._stored).reshape(hi - lo, nx).astype(self.dtype)


def _span(fh: BinaryIO, start: int, end: int) -> bytes:
    fh.seek(start)
    data = b""
    while len(data) < end - start:
        more = fh.read(end - start - len(data))
        if not more:
            break
        data += more
    return data


def _calibration(texts: list[str]) -> dict[str, float] | None:
    """The pixel size a MetaMorph plane description states (spatial-calibration-x, -y and -units, with the
    calibration switched on), in nm; None where the file states none. A plain TIFF's resolution tags describe
    print size and are not read."""
    for text in texts:
        if "<MetaData>" not in text:
            continue
        props: dict[str, str] = {}
        for key, value in PROP.findall(text):
            props.setdefault(key, value)
        unit = UNITS_NM.get(props.get("spatial-calibration-units", "").strip().lower())
        try:
            size = {axis: float(props[f"spatial-calibration-{axis}"]) for axis in "yx"}
        except (KeyError, ValueError):
            continue
        if props.get("spatial-calibration-state") == "on" and unit and all(0 < v < float("inf") for v in size.values()):
            return {axis: round(v * unit, 6) for axis, v in size.items()}
    return None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} reads one file at a plain url, one movie, and got {list(src.urls)}: each file is "
                         "its own series and its own array")
    return _Movie(io, src.urls[0])
