"""A movie kept whole in one file at an http URL, as one array with a t axis (tyx), every frame in it. Two kinds
of file, told apart by their first bytes:

- a plain multi-page TIFF that tifffile wrote with a shaped description (`{"shape": [300, 1024, 1024]}`) and
  deflated (or raw) grey pages in strips, each page's IFD lying before its strips, between the pages;
- a NumPy `.npz` whose array holds every frame (`np.savez_compressed`: one deflate stream; or `np.savez`).

Neither names its axes, so the binding does (`axes`). The frames are in the order the file has them: frame i is
page i of the TIFF (the i-th IFD of the chain), and index i along the first axis of the array. The pages, and
the planes of the array, count the axes before y and x in the order of the stated shape, the last one fastest.

The TIFF: a page of deflated strips has no place that can be computed, so the IFD chain is walked, as far as the
page that a read asks for and no further; `io` reads in blocks of 1 MiB, so an IFD costs a block. The blocks of
the IFDs ahead are asked for several at once, at the places the distance between the last two IFDs predicts;
the chain itself is then followed IFD by IFD, so a prediction that fails costs a request and never a wrong page.
A read decodes the strips its rows lie in.

The `.npz`: a deflate stream is inflated from its start. A read inflates up to its plane, and keeps the state of
the inflation at the planes it passes, so that every later read of a plane behind them inflates that plane only.
"""
import json
import re
import struct
import zipfile
import zlib
from io import BytesIO
from itertools import permutations, product
from pathlib import Path
from typing import Callable

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-shaped-deflate-npz-movie-i1417"
BLOCK = 1 << 20                           # `io` reads, and keeps, a file in blocks of this size
AHEAD = 8                                 # IFDs whose blocks are asked for at once, ahead of the walk
FEED = 1 << 16                            # compressed bytes handed to the inflation at a time
RUN_MAX = 8 * BLOCK                       # the longest stretch of a deflate stream asked for in one request
MARKS = 512                               # states of the inflation kept for one array, at most
LISTED = 16                               # arrays of an .npz that an error describes with dtype and shape
LEADING = "tzc"                           # what the numbers before y and x of a stated shape may be
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")       # the shaped description of tifffile before 2018
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}          # SampleFormat
COMPRESSIONS = {1: "raw", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
INFLATED = (8, 32946)                     # the compressions read here, beside 1 (raw)
WIDTH, LENGTH, BITS, COMPRESSION, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, ROWS_PER_STRIP, COUNTS, \
    SOFTWARE, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, DEPTH = (
        256, 257, 258, 259, 266, 270, 273, 274, 277, 278, 279, 305, 317, 322, 324, 339, 32997)
DEFAULTS = {COMPRESSION: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1, DEPTH: 1}


class _File:
    """One file's bytes by range. A host that gives no size or ignores Range has its file staged whole."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self.url = io, url
        self._many: Callable | None = getattr(io, "read_many", None)
        self._local: Path | None = None
        self._held: tuple[int, bytes] = (0, b"")    # the bytes last read, and where they start
        try:
            with io.open(url) as fh:
                self.size = fh.seek(0, 2)
        except NeedsFetch:
            self._stage()

    @property
    def staged(self) -> bool:
        return self._local is not None

    def _stage(self) -> None:
        self._local = self._io.fetch(self.url)
        self.size = self._local.stat().st_size

    def span(self, start: int, end: int) -> bytes:
        """Bytes [start, end), as one read of `io`: one request where the blocks are not held."""
        if start < 0 or end > self.size or end < start:
            raise ValueError(f"{self.url}: the file points at its bytes {start} to {end} and is {self.size} bytes "
                             "long: it is cut short, or not what its first bytes say")
        body = None
        if self._local is None:
            try:
                with self._io.open(self.url) as fh:
                    fh.seek(start)
                    body = fh.read(end - start)
            except NeedsFetch:          # a host that ignores Range says so at the first request
                self._stage()
        if body is None:
            with open(self._local, "rb") as fh:
                fh.seek(start)
                body = fh.read(end - start)
        if len(body) != end - start:
            raise ValueError(f"{self.url}: {len(body)} of the {end - start} bytes at offset {start} came, of a "
                             f"file of {self.size} bytes")
        return body

    def read(self, start: int, count: int) -> bytes:
        """`count` bytes at `start`, from what was last read where that holds them, else the blocks they lie in."""
        if count <= 0:
            return b""
        at, held = self._held
        if not (at <= start and start + count <= at + len(held)):
            if start < 0 or start + count > self.size:
                self.span(start, start + count)   # raises: outside the file
            at = start - start % BLOCK
            held = self.span(at, min(self.size, -(-(start + count) // BLOCK) * BLOCK))
            self._held = (at, held)
        return held[start - at:start - at + count]

    def warm(self, offsets: list[int]) -> None:
        """Ask for the blocks these offsets lie in, all at once, so that reads of them find the blocks held."""
        offsets = [o for o in offsets if 0 <= o < self.size]
        if self._local is None and self._many is not None and len(offsets) > 1:
            try:
                self._many([(self.url, o, o + 1) for o in offsets])
            except NeedsFetch:
                self._stage()

    def drop(self) -> None:
        self._held = (0, b"")


class _Planes:
    """An array whose planes of y x lie one behind the other: the axes before y and x count them, the last one
    fastest. `_rows(plane, lo, hi)` is what a kind of file reads."""

    url: str
    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype
    voxel_size_nm: dict[str, float] | None = None    # neither file states one that can be taken (README)
    _f: _File
    _cost: str                                       # what a read costs where the file is read by range

    @property
    def access(self) -> str:
        return "file" if self._f.staged else self._cost

    def _rows(self, plane: int, lo: int, hi: int) -> np.ndarray:
        raise NotImplementedError

    def _shape(self, url: str, axes: str, stated: tuple[int, ...]) -> None:
        self.url, self.axes = url, axes
        self._lead = (*stated[:-2], *(1,) * (len(axes) - len(stated)))
        self.shape = (*self._lead, *stated[-2:])
        self._count = int(np.prod(self._lead, dtype=np.int64)) if self._lead else 1

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"{self.url}: the region names {unknown} and the array's axes are {self.axes!r}")
        picks, kept = [], []            # per axis: the indices asked for; the lengths of the axes that stay
        for axis, n in zip(self.axes, self.shape):
            chosen = region.get(axis, slice(None))
            if isinstance(chosen, slice):
                picks.append(range(n)[chosen])
                kept.append(len(picks[-1]))
                continue
            i = int(chosen) + (n if int(chosen) < 0 else 0)
            if not 0 <= i < n:
                raise IndexError(f"{self.url}: {axis} = {chosen} is outside the array's {n} along {axis} "
                                 f"(axes {self.axes!r}, shape {list(self.shape)})")
            picks.append(range(i, i + 1))
        *lead, rows, cols = picks
        out = np.empty((*(len(p) for p in lead), len(rows), len(cols)), self.dtype)
        if out.size:
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            take = np.ix_(np.asarray(rows) - lo, np.asarray(cols))
            for where in product(*(range(len(p)) for p in lead)):
                index = [p[i] for p, i in zip(lead, where)]
                plane = int(np.ravel_multi_index(index, self._lead)) if index else 0
                out[where] = self._rows(plane, lo, hi)[take]
        return out.reshape(kept)


# ---------------------------------------------------------------------------------------------------- the TIFF


class _Tiff(_Planes):
    def __init__(self, f: _File, axes: str | None) -> None:
        self._f, url = f, f.url
        head = f.read(0, min(16, f.size))
        self._order = "<" if head[:2] == b"II" else ">"
        version = struct.unpack(self._order + "H", head[2:4])[0]
        if version == 42 and len(head) >= 8:
            self._big, first = False, struct.unpack(self._order + "I", head[4:8])[0]
        elif version == 43 and len(head) >= 16 and struct.unpack(self._order + "HH", head[4:8]) == (8, 0):
            self._big, first = True, struct.unpack(self._order + "Q", head[8:16])[0]
        else:
            raise ValueError(f"{url}: not a TIFF: it starts with {head[:8]!r}")

        tags, following = self._ifd(first)
        self._kind = self._what(tags, 0)
        ny, nx, bits, kind, compression, predictor = self._kind
        self._stored = np.dtype(f"{self._order}{KINDS[kind]}{bits // 8}")     # as the file holds it
        self.dtype = self._stored.newbyteorder("=")                           # the file's own
        rows = self._strips(tags, 0)[0]
        has = (f"page 0 is {ny} x {nx} {self.dtype}, {COMPRESSIONS[compression]}, "
               f"{-(-ny // rows)} strip(s) of {rows} rows")
        stated, named = self._stated(tags, has)
        if tuple(stated[-2:]) != (ny, nx):
            raise ValueError(f"{url}: the shaped description states shape {list(stated)} and {has}: the shape does "
                             f"not end in the page's rows and columns. {NAME} reads grey pages of y x pixels")
        self._shape(url, _axes(url, axes, named, stated, has, "the shaped description states"), stated)
        self._stated_shape = list(stated)
        # the IFDs found so far, in the order of the chain, and the one behind them (0 behind the last)
        self._ifds, self._following, self._warmed = [first], following, 1
        # a box costs the strips its rows lie in; a page that is one deflated strip costs the page
        self._cost = "chunk" if compression == 1 or rows < ny else "plane"
        f.drop()    # nothing is held between the open and a read: a binding opens many

    # -- structure

    def _ifd(self, offset: int) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """The IFD at `offset`: per tag its type, count and value field, and the offset of the IFD after it."""
        o, f = self._order, self._f
        counted, entry, pointer, letter = (8, 20, 8, "Q") if self._big else (2, 12, 4, "I")
        if offset <= 0 or offset + counted > f.size:
            raise ValueError(f"{f.url}: an IFD is said to lie at offset {offset} of a file of {f.size} bytes: the "
                             "file is cut short or not a TIFF")
        n = struct.unpack(o + ("Q" if self._big else "H"), f.read(offset, counted))[0]
        if not 0 < n <= 4096:
            raise ValueError(f"{f.url}: no IFD at offset {offset}: it would hold {n} tags")
        body = f.read(offset + counted, n * entry + pointer)
        tags = {}
        for i in range(n):
            tag, kind = struct.unpack_from(o + "HH", body, i * entry)
            count = struct.unpack_from(o + letter, body, i * entry + 4)[0]
            tags[tag] = (kind, count, body[i * entry + 4 + pointer:(i + 1) * entry])
        return tags, struct.unpack_from(o + letter, body, n * entry)[0]

    def _values(self, tags: dict, tag: int) -> tuple[int, ...] | bytes | None:
        """A tag's whole numbers, or its bytes (text), or None where the IFD has no such tag."""
        if tag not in tags:
            return None
        kind, count, field = tags[tag]
        if kind not in SIZES:
            raise ValueError(f"{self._f.url}: tag {tag} has the unknown field type {kind}")
        length = SIZES[kind] * count
        if length <= len(field):
            data = field[:length]
        else:
            data = self._f.read(struct.unpack(self._order + ("Q" if self._big else "I"), field)[0], length)
        if kind in WHOLE:
            return struct.unpack(f"{self._order}{count}{WHOLE[kind]}", data)
        return data

    def _one(self, tags: dict, tag: int) -> int | None:
        values = self._values(tags, tag)
        if values is None or len(values) == 0 or isinstance(values, bytes):
            return DEFAULTS.get(tag)
        return int(values[0])

    def _what(self, tags: dict, page: int) -> tuple[int, int, int, int, int, int]:
        """What a page is: rows, columns, bits, sample format, compression, predictor. Raises for a page that is
        not grey strips stored raw or deflated."""
        ny, nx, bits = (self._one(tags, t) for t in (LENGTH, WIDTH, BITS))
        kind, compression, predictor = (self._one(tags, t) for t in (FORMAT, COMPRESSION, PREDICTOR))
        samples = self._one(tags, SAMPLES)
        if not ny or not nx:
            raise ValueError(f"{self._f.url}: page {page} states no size (ImageLength {ny}, ImageWidth {nx})")
        is_ = (f"page {page} is {ny} x {nx}, {samples} sample(s) of {bits} bits, "
               f"{COMPRESSIONS.get(compression, f'compression {compression}')}")
        wrong = None
        if TILE_WIDTH in tags or TILE_OFFSETS in tags:
            wrong = "it is tiled"
        elif samples != 1:
            wrong = f"it has {samples} samples a pixel (colour, or channels in a page)"
        elif compression != 1 and compression not in INFLATED:
            wrong = f"it is compressed with {COMPRESSIONS.get(compression, compression)}"
        elif kind not in KINDS or bits not in (8, 16, 32, 64) or (kind == 3 and bits == 8):
            wrong = f"its samples are of {bits} bits in sample format {kind}"
        elif predictor not in (1, 2) or (predictor == 2 and kind == 3):
            wrong = f"it has the predictor {predictor}" + (" on floats" if predictor == 2 else "")
        elif self._one(tags, FILL_ORDER) != 1 or self._one(tags, ORIENTATION) != 1 or self._one(tags, DEPTH) != 1:
            wrong = (f"its FillOrder is {self._one(tags, FILL_ORDER)}, its Orientation "
                     f"{self._one(tags, ORIENTATION)} and its ImageDepth {self._one(tags, DEPTH)}")
        if wrong:
            raise ValueError(f"{self._f.url}: {is_}: {wrong}. {NAME} reads grey pages kept in strips, stored raw or "
                             "deflated, with no predictor or the horizontal one")
        return ny, nx, bits, kind, compression, predictor

    def _strips(self, tags: dict, page: int) -> tuple[int, tuple[int, ...], tuple[int, ...]]:
        """Rows a strip, and each strip's offset and length in the file."""
        ny, nx = self._kind[0], self._kind[1]
        rows = min(self._one(tags, ROWS_PER_STRIP) or ny, ny)
        offsets, counts = self._values(tags, OFFSETS), self._values(tags, COUNTS)
        n = -(-ny // rows)
        if offsets is None or isinstance(offsets, bytes) or len(offsets) != n:
            raise ValueError(f"{self._f.url}: page {page} of {ny} rows in strips of {rows} needs {n} strip offsets "
                             f"and has {'none' if offsets is None else len(offsets)}")
        if self._kind[4] == 1:      # stored raw: a strip is its rows, whatever StripByteCounts says
            counts = tuple(min(rows, ny - i * rows) * nx * self._stored.itemsize for i in range(n))
        elif counts is None or isinstance(counts, bytes) or len(counts) != n:
            raise ValueError(f"{self._f.url}: page {page} has {n} strips and "
                             f"{'no' if counts is None else len(counts)} strip lengths")
        for offset, count in zip(offsets, counts):
            if offset <= 0 or offset + count > self._f.size:
                raise ValueError(f"{self._f.url}: a strip of page {page} is said to lie at bytes {offset} to "
                                 f"{offset + count} of a file of {self._f.size} bytes: the file is cut short")
        return rows, tuple(offsets), tuple(counts)

    def _stated(self, tags: dict, has: str) -> tuple[tuple[int, ...], str | None]:
        """The shape the shaped description states, and the axes where it names them."""
        url = self._f.url
        text = self._values(tags, DESCRIPTION)
        text = text.split(b"\0")[0].decode("utf-8", "replace").strip() if isinstance(text, bytes) else ""
        software = self._values(tags, SOFTWARE)
        software = software.split(b"\0")[0].decode("utf-8", "replace") if isinstance(software, bytes) else ""
        shape, named = None, None
        for line in reversed(text.splitlines()):    # tifffile's own description is the last, behind a user's
            try:
                said = json.loads(line)
            except ValueError:
                old = OLD_SHAPE.search(line)
                said = {"shape": [int(v) for v in old[1].replace(" ", "").split(",") if v]} if old else None
            if isinstance(said, dict) and isinstance(said.get("shape"), list):
                shape, named = said["shape"], said.get("axes")
                break
        if shape is None or len(shape) < 2 or not all(isinstance(v, int) and v > 0 for v in shape):
            raise ValueError(f"{url}: no shaped description of tifffile ({{\"shape\": [...]}}) on page 0; its "
                             f"description is {text[:200]!r}, its software {software[:80]!r}, and {has}. {NAME} "
                             "reads a TIFF whose first page states the shape of the stack (an ImageJ, OME or "
                             "Micro-Manager TIFF states its axes in its own way and has its own snippets)")
        if len(shape) > 2 + len(LEADING):
            raise ValueError(f"{url}: the shaped description states shape {shape}: more than {len(LEADING)} axes "
                             f"before y and x; {has}")
        named = named.lower() if isinstance(named, str) and len(named) == len(shape) else None
        return tuple(shape), named if named is not None and _fits(named, len(shape)) else None

    # -- the chain

    def _reach(self, page: int) -> int:
        """The offset of page `page`'s IFD: the chain is walked from the last IFD found up to it."""
        f = self._f
        while len(self._ifds) <= page:
            at, found = self._following, len(self._ifds)
            if at == 0:
                raise ValueError(f"{f.url}: the file has {found} page(s), where the shaped description states shape "
                                 f"{self._stated_shape}, {self._count} pages: page {page} is not there")
            if found >= self._warmed and page > found:
                # the IFDs ahead lie about a page apart, as far as the last two do: their blocks at once
                step = at - self._ifds[-1]
                ahead = min(AHEAD, page - found + 1)
                f.warm([at + j * step for j in range(ahead)] if step > 0 else [])
                self._warmed = found + ahead
            self._following = self._ifd(at)[1]
            self._ifds.append(at)
        return self._ifds[page]

    def _page(self, page: int) -> tuple[int, tuple[int, ...], tuple[int, ...]]:
        """Page `page`'s strips, from its own IFD, which must describe a page like page 0."""
        tags, _ = self._ifd(self._reach(page))
        what = self._what(tags, page)
        if what != self._kind:
            raise ValueError(f"{self._f.url}: page {page} is not like page 0 (rows, columns, bits, sample format, "
                             f"compression, predictor): {what} against {self._kind}. The pages of one shaped "
                             "stack are alike")
        return self._strips(tags, page)

    # -- pixels

    def _rows(self, plane: int, lo: int, hi: int) -> np.ndarray:
        ny, nx, _, _, compression, predictor = self._kind
        rows, offsets, counts = self._page(plane)
        first, last = lo // rows, (hi - 1) // rows
        row = nx * self._stored.itemsize
        if compression == 1:        # the rows asked for, and no other
            spans = [(offsets[s] + (max(lo, s * rows) - s * rows) * row,
                      (min(hi, (s + 1) * rows, ny) - max(lo, s * rows)) * row) for s in range(first, last + 1)]
        else:
            spans = [(offsets[s], counts[s]) for s in range(first, last + 1)]
        start, end = min(o for o, _ in spans), max(o + c for o, c in spans)
        whole = self._f.span(start, end) if end - start <= 2 * sum(c for _, c in spans) + BLOCK else None
        parts = []
        for s, (offset, count) in zip(range(first, last + 1), spans):
            data = whole[offset - start:offset - start + count] if whole is not None else self._f.read(offset, count)
            if compression == 1:
                parts.append(np.frombuffer(data, self._stored).reshape(-1, nx))
                continue
            high = min(rows, ny - s * rows)     # the rows this strip holds
            try:
                data = zlib.decompress(data)
            except zlib.error as error:
                raise ValueError(f"{self._f.url}: strip {s} of page {plane} does not inflate: {error}") from None
            if len(data) < high * row:
                raise ValueError(f"{self._f.url}: strip {s} of page {plane} inflates to {len(data)} bytes, where "
                                 f"its {high} rows of {nx} {self.dtype} take {high * row}")
            strip = np.frombuffer(data, self._stored, high * nx).reshape(high, nx)
            if predictor == 2:      # each sample is stored as its difference from the one to its left
                strip = np.cumsum(strip, axis=1, dtype=self.dtype)
            parts.append(strip[max(lo, s * rows) - s * rows:min(hi, (s + 1) * rows) - s * rows])
        self._f.drop()
        out = parts[0] if len(parts) == 1 else np.concatenate(parts)
        return out.astype(self.dtype, copy=False)


# ---------------------------------------------------------------------------------------------------- the .npz


class _Npz(_Planes):
    def __init__(self, f: _File, key: str | None, axes: str | None) -> None:
        self._f, url = f, f.url
        self._run: tuple[int, bytes] = (0, b"")     # the stretch of a deflate stream last asked for, and where
        self._window = BLOCK
        members = self._members()
        arrays = {m.filename[:-4]: m for m in members if m.filename.endswith(".npy")}
        if not arrays:
            raise ValueError(f"{url}: a zip that holds no .npy member, so not an .npz; its members: "
                             f"{[m.filename for m in members][:20]}")
        if key is not None and key.endswith(".npy") and key not in arrays:
            key = key[:-4]
        if key is None and len(arrays) > 1 or key is not None and key not in arrays:
            said = "is needed, the name of the array to read, since the .npz holds several" if key is None \
                else f"is {key!r}, and the .npz has no array of that name"
            raise ValueError(f"{url}: params.key {said}; arrays of the .npz (dtype, stored shape): "
                             f"{self._listing(arrays)}")
        self._name = key if key is not None else next(iter(arrays))
        self._start, self._end, self._deflated, stated, stored, self._head = self._open(arrays[self._name])
        self._stored, self.dtype = stored, stored.newbyteorder("=")
        has = f"array {self._name!r} is {self.dtype} {list(stated)}"
        if len(stated) < 2 or len(stated) > 2 + len(LEADING) or not all(stated):
            raise ValueError(f"{url}: {has}: {NAME} reads an array of 2 to {2 + len(LEADING)} dimensions that ends "
                             "in y and x, with no empty axis")
        self._shape(url, _axes(url, axes, None, stated, has, f"array {self._name!r} has"), stated)
        ny, nx = stated[-2:]
        self._plane = ny * nx * stored.itemsize
        # deflated: the inflation's state at the start of every `_stride`-th plane passed so far, by plane, with
        # the place in the file its next byte comes from; the first is made by the first read
        self._stride = -(-self._count // MARKS)
        self._marks: dict[int, tuple[object, int]] = {}
        self._last: tuple[int, np.ndarray | None] = (-1, None)      # the plane last inflated
        # stored: a box costs its rows; deflated: its plane, once the planes before it were passed
        self._cost = "plane" if self._deflated else "chunk"
        self._run = (0, b"")    # nothing is held between the open and a read
        f.drop()

    # -- structure

    def _members(self) -> list[zipfile.ZipInfo]:
        """The zip's directory, read from the file's end."""
        f = self._f

        class Tail:                 # zipfile asks for the end of the file and its directory, by seek and read
            def __init__(self) -> None:
                self.at = 0

            def seek(self, offset: int, whence: int = 0) -> int:
                self.at = offset + (0, self.at, f.size)[whence]
                return self.at

            def tell(self) -> int:
                return self.at

            def read(self, count: int | None = -1) -> bytes:
                end = f.size if count is None or count < 0 else min(f.size, self.at + count)
                data = f.read(self.at, end - self.at) if end > self.at else b""
                self.at += len(data)
                return data

            def seekable(self) -> bool:
                return True

        try:
            with zipfile.ZipFile(Tail()) as z:
                return z.infolist()
        except zipfile.BadZipFile as error:
            raise ValueError(f"{f.url}: starts like a zip and its directory cannot be read ({error}): an .npz cut "
                             "short?") from None

    def _open(self, member: zipfile.ZipInfo) -> tuple[int, int, bool, tuple[int, ...], np.dtype, int]:
        """Where a member's bytes lie, whether they are deflated, and what its .npy header says: shape, dtype and
        the header's own length."""
        f, name = self._f, member.filename
        if member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(f"{f.url}: member {name!r} is encrypted or compressed with method "
                             f"{member.compress_type}; np.savez stores and np.savez_compressed deflates")
        local = f.read(member.header_offset, 30)
        if local[:4] != b"PK\x03\x04":
            raise ValueError(f"{f.url}: no zip member header at offset {member.header_offset} for {name!r}")
        start = member.header_offset + 30 + sum(struct.unpack("<HH", local[26:30]))
        end = start + member.compress_size
        if end > f.size:
            raise ValueError(f"{f.url}: member {name!r} ends at byte {end} of a file of {f.size}: cut short")
        deflated = member.compress_type == zipfile.ZIP_DEFLATED

        def first(count: int) -> bytes:
            count = min(count, member.file_size)
            if not deflated:
                return f.read(start, count)
            return self._inflate(zlib.decompressobj(-15), start, end, count)[0]

        head = first(12)
        if head[:6] != b"\x93NUMPY" or len(head) < 12:
            raise ValueError(f"{f.url}: member {name!r} is no .npy file: it starts with {head[:8]!r}")
        version = (head[6], head[7])
        if version not in ((1, 0), (2, 0)):
            raise ValueError(f"{f.url}: member {name!r} is an .npy of format version {version[0]}.{version[1]}; "
                             f"{NAME} reads 1.0 and 2.0")
        length = 10 + struct.unpack("<H", head[8:10])[0] if version == (1, 0) else 12 + struct.unpack("<I", head[8:12])[0]
        if length > BLOCK:
            raise ValueError(f"{f.url}: member {name!r} states a header of {length} bytes")
        text = BytesIO(first(length))
        try:
            np.lib.format.read_magic(text)
            read = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
            shape, fortran, dtype = read(text)
        except ValueError as error:
            raise ValueError(f"{f.url}: the .npy header of member {name!r} cannot be read: {error}") from None
        if dtype.kind not in "biuf" or dtype.hasobject:
            raise ValueError(f"{f.url}: array {name[:-4]!r} is of dtype {dtype} {list(shape)}: {NAME} reads bool, "
                             "integer and float arrays (an object array is pickled, and is never unpickled)")
        if fortran and len(shape) > 1:
            raise ValueError(f"{f.url}: array {name[:-4]!r} ({dtype} {list(shape)}) is stored in Fortran order, its "
                             f"first axis fastest: its planes of y x do not lie one behind the other. {NAME} reads "
                             "C order")
        takes = length + int(np.prod(shape, dtype=np.int64)) * dtype.itemsize
        if member.file_size != takes:
            raise ValueError(f"{f.url}: member {name!r} is {member.file_size} bytes long and its header's {dtype} "
                             f"{list(shape)} takes {takes}")
        return start, end, deflated, tuple(int(v) for v in shape), dtype, length

    def _listing(self, arrays: dict[str, zipfile.ZipInfo]) -> str:
        said = []
        for name, member in list(arrays.items())[:LISTED]:
            try:
                _, _, _, shape, dtype, _ = self._open(member)
                said.append(f"{name} ({dtype.newbyteorder('=')} {list(shape)})")
            except ValueError as error:
                said.append(f"{name} (not read: {str(error)[:120]})")
        more = len(arrays) - len(said)
        return ", ".join(said) + (f", and {more} more: {list(arrays)[LISTED:LISTED + 40]}" if more else "")

    # -- pixels

    def _fed(self, at: int, end: int) -> bytes:
        """Up to FEED bytes of the stream at `at`. The stream is asked for in stretches that double while a read
        goes on through it, from a block to 8 MiB: a host takes seconds to answer a request of any length."""
        start, held = self._run
        if not start <= at < start + len(held):
            self._window = min(2 * self._window, RUN_MAX) if at == start + len(held) and held else BLOCK
            start = at - at % BLOCK
            held = self._f.span(start, min(-(-end // BLOCK) * BLOCK, self._f.size, start + self._window))
            self._run = (start, held)
        return held[at - start:min(at - start + FEED, end - start)]

    def _inflate(self, state: object, at: int, end: int, count: int) -> tuple[bytes, int]:
        """The next `count` bytes that `state` inflates from the stream at `at`, and where the stream goes on."""
        out, left = [], count
        while left:
            fed = b"" if state.eof else self._fed(at, end)
            if not fed:
                raise ValueError(f"{self._f.url}: the deflate stream of the array ends {left} bytes before the "
                                 f"{count} asked of it: the member is cut short")
            try:
                piece = state.decompress(fed, left)
            except zlib.error as error:
                raise ValueError(f"{self._f.url}: the member does not inflate at byte {at}: {error}") from None
            at += len(fed) - len(state.unconsumed_tail)
            left -= len(piece)
            out.append(piece)
        return b"".join(out), at

    def _inflated(self, plane: int) -> np.ndarray:
        """Plane `plane` of a deflated array: inflated from the nearest state kept before it."""
        if self._last[0] == plane:
            return self._last[1]
        self._last = (-1, None)
        if not self._marks:     # the stream's start, behind the .npy header
            state = zlib.decompressobj(-15)
            self._marks[0] = (state, self._inflate(state, self._start, self._end, self._head)[1])
        begin = min(plane - plane % self._stride, max(self._marks))
        kept, at = self._marks[begin]
        state, data = kept.copy(), b""
        for i in range(begin, plane + 1):
            if i % self._stride == 0 and i not in self._marks:
                self._marks[i] = (state.copy(), at)
            data, at = self._inflate(state, at, self._end, self._plane)
        if (plane + 1) % self._stride == 0 and plane + 1 < self._count and plane + 1 not in self._marks:
            self._marks[plane + 1] = (state.copy(), at)
        self._last = (plane, np.frombuffer(data, self._stored).reshape(self.shape[-2:]))
        return self._last[1]

    def _rows(self, plane: int, lo: int, hi: int) -> np.ndarray:
        if self._deflated:
            return self._inflated(plane)[lo:hi].astype(self.dtype, copy=False)
        nx = self.shape[-1]
        row = nx * self._stored.itemsize
        at = self._start + self._head + plane * self._plane + lo * row
        data = self._f.span(at, at + (hi - lo) * row)
        return np.frombuffer(data, self._stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)


# ---------------------------------------------------------------------------------------------------- shared


def _fits(axes: str, numbers: int) -> bool:
    """Whether `axes` can name a stated shape of `numbers` numbers: y and x last, t, z or c before, each once; a
    shape of [y, x] alone also takes axes of length 1 before it."""
    lead = axes[:-2]
    return (axes.endswith("yx") and set(lead) <= set(LEADING) and len(set(lead)) == len(lead)
            and (len(axes) == numbers or (numbers == 2 and len(axes) > 2)))


def _axes(url: str, asked: object, named: str | None, stated: tuple[int, ...], has: str, states: str) -> str:
    if asked is None and named is not None:
        return named
    if asked is None and len(stated) == 2:
        return "yx"
    if isinstance(asked, str) and _fits(asked, len(stated)):
        return asked
    fit = ["".join(p) + "yx" for p in permutations(LEADING, len(stated) - 2)]
    if len(stated) == 2:
        fit += ["tyx"]
    choices = " or ".join(repr(a) for a in fit)
    problem = "is needed" if asked is None else f"is {asked!r}, which does not fit"
    raise ValueError(f"{url}: params.axes {problem}: {states} shape {list(stated)} and names no axes; {has}. It "
                     f"takes one letter of 'tczyx' for each of the {len(stated)} numbers, each once, with y and x "
                     f"last: {choices}. Which it is comes from the record: a file whose pages or planes are the "
                     "frames of a movie is t")


def open_array(src: Source, io: IO) -> Array:
    urls, params = list(src.urls), dict(src.params)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError(f"{NAME} reads one file at a plain url, one array a file, and got {len(urls)} url(s)"
                         f"{': ' + urls[0] if urls else ''}. It takes no zip member and no glob: a movie in "
                         "several files is another snippet's")
    url, key, axes = urls[0], params.get("key"), params.get("axes")
    f = _File(io, url)
    head = f.read(0, min(8, f.size))
    if head[:2] in (b"II", b"MM") and head[2:4] in (b"*\0", b"\0*", b"+\0", b"\0+"):
        if key is not None:
            raise ValueError(f"{url}: params.key is {key!r} and the file is a TIFF, which is one array: key names "
                             "an array of an .npz")
        return _Tiff(f, axes)
    if head[:4] == b"PK\x03\x04":
        return _Npz(f, None if key is None else str(key), axes)
    raise ValueError(f"{url}: neither a TIFF nor an .npz (a zip): it starts with {head!r}. {NAME} reads a "
                     "shaped TIFF of tifffile and an array of an .npz")
