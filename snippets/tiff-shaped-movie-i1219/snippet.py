"""One plain multi-page TIFF at an http URL, written by tifffile with a shaped description
(`{"shape": [266, 705, 753]}`) and uncompressed grey pages: a movie whose pages are its frames, as one array
with a t axis (tyx), every frame in it. The description names no axes, so the binding does (`axes`).

Frame i is page i of the file: the pages count the axes before y and x in the order of the stated shape, the
last one fastest, which is how tifffile writes an array. Nothing is sorted and nothing is taken from names.

Opening costs the first block of the file: the first IFD and its description. The lengths of the axes are the
stated shape's, y, x and the dtype are page 0's. A read asks for the rows it covers, by range, at the offsets
that the page's own IFD gives; the file is never staged, whatever its size. tifffile writes such a file as one
IFD, every page's pixels, and the other IFDs behind them, so the IFDs of a movie of hundreds of frames are one
request for the end of the file. They are walked before the first pixel is returned, and the number of pages
is compared with the stated shape then.

A file of one page whose description states `[y, x]` is a movie of one frame under `axes: tyx`.
"""
import json
import re
import struct
from itertools import permutations, product
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-shaped-movie-i1219"
WINDOW = 1 << 20                          # bytes asked for where an IFD is not in what was last read
LEADING = "tzc"                           # what the numbers before y and x of a stated shape may be
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")       # the shaped description of tifffile before 2018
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


class _Movie:
    def __init__(self, io: IO, url: str, axes: str | None):
        self._io, self._url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)
        self._local: Path | None = None             # the whole file, for a host that cannot be read by range
        self._window: tuple[int, bytes] = (0, b"")  # the bytes last read for the file's structure, and where
        self.access = "chunk"                       # a read costs the rows it covers
        try:
            self._size = self._length()
        except NeedsFetch:      # no size: nothing is known before the whole file
            self._stage()
        head = self._at(0, 16)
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
        has = f"page 0 is {ny} x {nx} {self.dtype}, stored raw"
        stated, named = self._stated(tags, has)
        if tuple(stated[-2:]) != (ny, nx):
            raise ValueError(f"{url}: the shaped description states shape {stated} and {has}: the shape does not "
                             f"end in the page's rows and columns. {NAME} reads grey pages of y x pixels")
        lead = stated[:-2]
        self.axes = _axes(url, axes, named, stated, has)
        self.shape: tuple[int, ...] = (*lead, *(1,) * (len(self.axes) - len(stated)), ny, nx)
        self._npages = int(np.prod(lead, dtype=np.int64)) if lead else 1
        self.voxel_size_nm = None       # a shaped description states none; resolution tags describe print size

        self._tables: list[tuple[int, np.ndarray]] = [self._strips(tags, 0)]   # per page: rows a strip, offsets
        self._next = following                                                   # the next IFD, 0 behind the last
        if (self._npages == 1) != (following == 0):
            raise ValueError(f"{url}: the shaped description states shape {stated}, {self._npages} page(s), and "
                             f"the file has {'more' if following else 'one'}")
        # tifffile's layout: the IFDs of pages 1.. lie together behind every page's pixels, which is when what
        # follows the second IFD is too short to hold the other pages: walking them all then costs the end of the
        # file. IFDs that lie between the pages are walked only as far as a read needs.
        others = (self._npages - 1) * ny * nx * self._stored.itemsize
        self._together = following > 0 and self._size - following < others
        self._window = (0, b"")         # nothing is held between the open and a read: a binding opens hundreds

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

    def _ifd(self, offset: int, page: int) -> tuple[dict[int, list[tuple[int, int, bytes]]], int]:
        """The entries of the IFD at `offset` by tag, each (type, count, the value field), and the next IFD's
        offset. A tag may come twice (two descriptions)."""
        o, (count_fmt, entry, offset_fmt) = self._order, (("Q", 20, "Q") if self._big else ("H", 12, "I"))
        try:
            n = struct.unpack(o + count_fmt, self._at(offset, struct.calcsize(count_fmt)))[0]
            body = self._at(offset + struct.calcsize(count_fmt), n * entry + struct.calcsize(offset_fmt))
        except ValueError as e:
            raise ValueError(f"{e} (the IFD of page {page})") from None
        tags: dict[int, list[tuple[int, int, bytes]]] = {}
        for i in range(n):
            tag, kind = struct.unpack(o + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(o + count_fmt.replace("H", "I"), body[i * entry + 4:i * entry + entry // 2 + 2])[0]
            tags.setdefault(tag, []).append((kind, count, body[i * entry + entry // 2 + 2:(i + 1) * entry]))
        return tags, struct.unpack(o + offset_fmt, body[n * entry:])[0]

    def _values(self, field: tuple[int, int, bytes]) -> bytes:
        """The bytes of a field's values: in the field itself when they fit, else where it points."""
        kind, count, value = field
        size = SIZES.get(kind, 1) * count
        if size <= len(value):
            return value[:size]
        return self._at(struct.unpack(self._order + ("Q" if self._big else "I"), value)[0], size)

    def _whole(self, tags: dict, tag: int) -> np.ndarray | None:
        """The whole numbers of a tag; None where the IFD has none."""
        if tag not in tags:
            return None if tag not in DEFAULTS else np.array([DEFAULTS[tag]], np.int64)
        field = tags[tag][0]
        if field[0] not in WHOLE:
            raise ValueError(f"{self._url}: tag {tag} has field type {field[0]}, not whole numbers")
        return np.frombuffer(self._values(field), self._order + WHOLE[field[0]]).astype(np.int64)

    def _text(self, tags: dict, tag: int) -> list[str]:
        return [self._values(field).split(b"\0")[0].decode("utf-8", "replace")
                for field in tags.get(tag, []) if field[0] == 2]

    def _what(self, tags: dict, page: int) -> tuple[int, ...]:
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

    def _strips(self, tags: dict, page: int) -> tuple[int, np.ndarray]:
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

    def _stated(self, tags: dict, has: str) -> tuple[list[int], str | None]:
        """The shape the shaped description states, and the axes when it names them. Raises ValueError, with
        what the file says instead, for a file without one."""
        texts = self._text(tags, DESCRIPTION)
        for text in texts:              # tifffile writes its own after one the user gave
            meta, shape = None, None
            if text.startswith("{") and '"shape"' in text:
                try:
                    meta = json.loads(text)
                except ValueError:
                    meta = None
                shape = meta.get("shape") if isinstance(meta, dict) else None
            elif old := OLD_SHAPE.match(text):
                shape = [int(n) for n in old[1].replace(" ", "").split(",") if n]
            if (isinstance(shape, list) and len(shape) >= 2
                    and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
                named = meta.get("axes") if isinstance(meta, dict) else None
                return shape, named if isinstance(named, str) else None
        said = texts[0][:200] if texts else None
        software = (self._text(tags, SOFTWARE) or [None])[0]
        raise ValueError(f"{self._url}: no shaped description: {NAME} takes the frames of a movie from the "
                         f"description tifffile writes with an array ({{\"shape\": [t, y, x]}}), and this file's "
                         f"says {said!r} (software {software!r}; {has}). An ImageJ, OME or Micro-Manager TIFF "
                         "states its axes itself and is another reader's")

    def _page(self, k: int) -> tuple[int, np.ndarray]:
        """The strips of page k, which must be a page like page 0. The IFDs are walked as far as page k, and the
        walk compares the number of pages with the stated shape when it gets to the last."""
        while len(self._tables) <= k:
            page = len(self._tables)
            if self._next == 0:
                raise ValueError(f"{self._url}: the shaped description states shape {list(self.shape)}, "
                                 f"{self._npages} pages, and the file has {page}")
            tags, following = self._ifd(self._next, page)
            what = self._what(tags, page)
            if what != self._kind:
                raise ValueError(f"{self._url}: page {page} is {what[0]} x {what[1]} of {what[2]} bits, page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are not frames of "
                                 "one movie")
            self._tables.append(self._strips(tags, page))
            self._next = following
            if len(self._tables) == self._npages and following:
                raise ValueError(f"{self._url}: the shaped description states shape {list(self.shape)}, "
                                 f"{self._npages} pages, and the file has more: another series, or a "
                                 "description that is not the file's")
        return self._tables[k]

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
        lead, (ny, nx) = self.shape[:-2], self.shape[-2:]
        picks = [region.get(axis, slice(None)) for axis in self.axes[:-2]]
        indices = [range(n)[p] if isinstance(p, slice) else [range(n)[p]] for n, p in zip(lead, picks)]
        kept = tuple(len(r) for r, p in zip(indices, picks) if isinstance(p, slice))
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        rows = range(ny)[y] if isinstance(y, slice) else range(range(ny)[y], range(ny)[y] + 1)
        pages = [int(np.ravel_multi_index(index, lead)) if lead else 0 for index in product(*indices)]
        if not pages or len(rows) == 0:
            empty = np.empty((len(rows), nx), self.dtype)[:, x]
            block = np.empty((len(pages), *empty.shape), self.dtype)
        else:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            block = self._rows(pages, lo, hi)
            if rows.step != 1:
                block = block[:, np.arange(rows.start, rows.stop, rows.step) - lo]
            block = block[:, :, x]
        block = block.reshape(kept + block.shape[1:])
        return block if isinstance(y, slice) else block.reshape(kept + block.shape[len(kept) + 1:])

    def _rows(self, pages: list[int], lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of each page, full width, as (pages, rows, columns): the rows' own bytes, asked for
        together, bytes that follow each other in the file as one span."""
        if self._together:
            self._page(self._npages - 1)        # every IFD, and the count of the pages, before the first pixel
        nx, row = self.shape[-1], self.shape[-1] * self._stored.itemsize
        spans: list[list[int]] = []
        for k in pages:
            rps, offsets = self._page(k)
            for i in range(lo // rps, (hi - 1) // rps + 1):
                top = i * rps
                a, b = max(lo, top), min(hi, top + rps)
                start, end = int(offsets[i]) + (a - top) * row, int(offsets[i]) + (b - top) * row
                if spans and spans[-1][1] == start:
                    spans[-1][1] = end
                else:
                    spans.append([start, end])
        data = b"".join(self._get([(start, end) for start, end in spans]))
        return np.frombuffer(data, self._stored).reshape(len(pages), hi - lo, nx).astype(self.dtype)


def _span(fh: BinaryIO, start: int, end: int) -> bytes:
    fh.seek(start)
    data = b""
    while len(data) < end - start:
        more = fh.read(end - start - len(data))
        if not more:
            break
        data += more
    return data


def _axes(url: str, given: str | None, named: str | None, stated: list[int], has: str) -> str:
    """The array's axes: `params.axes`, else those the description names, else yx for a stated [y, x]. One
    letter for each number of the stated shape, y and x last; a stated [y, x], one page, also takes leading
    axes, each of length 1. Raises ValueError with the stated shape and the values that fit."""
    lead = len(stated) - 2

    def fits(axes: object, numbers: int) -> bool:
        return (isinstance(axes, str) and len(axes) == numbers + 2 and axes.endswith("yx")
                and len(set(axes)) == len(axes) and set(axes[:-2]) <= set(LEADING))

    named = named.lower() if isinstance(named, str) and fits(named.lower(), lead) else None
    if lead > len(LEADING):
        raise ValueError(f"{url}: the shaped description states shape {stated}: {lead} numbers before y and x, "
                         f"and an array has at most t, z and c there ({has})")
    if given is None and (named or lead == 0):
        return named or "yx"
    if given is not None and (fits(given, lead) or (lead == 0 and any(fits(given, n) for n in (1, 2, 3)))):
        return given
    if lead:
        choices = " or ".join(repr("".join(p) + "yx") for p in permutations(LEADING, lead))
        takes = (f"one letter of 'tczyx' for each of the {len(stated)} numbers, each once, with y and x last, the "
                 f"axes of a page: {choices}")
    else:
        takes = ("'yx', or 'yx' behind axes of length 1 for a file of one page: 'tyx' (a movie of one frame), "
                 "'zyx', 'cyx', 'tzyx'")
    names = f"names axes {named!r}" if named else "names no axes"
    problem = "is needed" if given is None else f"{given!r} does not fit"
    raise ValueError(f"{url}: params.axes {problem}: the shaped description states shape {stated} and {names}; "
                     f"{has}. It takes {takes}. Which it is comes from the record: pages that are the frames of "
                     "a movie are t")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one movie, and got {len(src.urls)} urls: each file is its own "
                         "array, and a label is given the url of its own file")
    axes = src.params.get("axes")
    if axes is not None and not isinstance(axes, str):
        raise ValueError(f"{src.urls[0]}: params.axes is {axes!r}, not a string such as 'tyx'")
    return _Movie(io, src.urls[0], axes)
