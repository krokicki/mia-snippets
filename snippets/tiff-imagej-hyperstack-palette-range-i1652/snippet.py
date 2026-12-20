"""One ImageJ hyperstack TIFF (a plain URL, or a zip member), whole, as one array whose axes before y and x are
the ones the ImageJ header counts, named by the header or, where the header names them wrongly, by the binding.
Its pages are grey or palette, and the array holds what they store.

ImageJ keeps a hyperstack as one page of one sample per image and counts the pages in page 0's description
(`images=276 / channels=3 / frames=92`), channels fastest, then slices, then frames:

    page = (frame * slices + slice) * channels + channel

The array has one axis for each count above 1, in that order (t, z, c), then y and x, and index i on an axis is
the i-th frame, slice or channel of that formula: nothing is sorted and nothing is taken from a name. A
time-lapse that ImageJ saved with its time points as slices (`slices=264` and no `frames`: what ImageJ writes
when nobody set the frames) is a series all the same: `axes: tcyx` in the binding names the file's slice axis t.
The param renames axes, it never reorders pages.

ImageJ saves an 8-bit image that is shown through a colour LUT (a composite's red channel, `mode=composite`) as
photometric PALETTE: the pixels are the same measured values, and the page's ColorMap is the LUT a viewer shows
them through. The values are returned as stored and the ColorMap is never applied. A ColorMap is looked at only
to tell a display LUT from the colour table of an indexed-colour picture, whose stored values measure nothing:
each of its red, green and blue must rise, fall or stay along the stored value, or the binding says that it is
a LUT (`colormap_is_lut`).

The pages are stored raw, so a row is a byte range: opening costs the first block of the file (the first IFD
and its description) and the place where the other pages' IFDs lie together (behind the pixels in a file ImageJ
or tifffile wrote), every one of them read and compared with page 0 and their number with the header's. A read
asks for the rows it covers of the pages it names, at the offsets each page's own IFD gives, and for nothing
else of the file.
"""
import operator
import struct
from itertools import permutations, product
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-imagej-hyperstack-palette-range-i1652"
WINDOW = 1 << 20                # bytes asked for where a piece of the file's structure is not in what was last read
COUNTS = (("t", "frames"), ("z", "slices"), ("c", "channels"))      # ImageJ's page order, the last one fastest
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}                                    # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
UNITS_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7, "m": 1e9}                         # ImageJ's unit= of the calibration
WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, \
    ROWS_PER_STRIP, BYTE_COUNTS, X_RESOLUTION, Y_RESOLUTION, PREDICTOR, COLORMAP, TILE_WIDTH, TILE_OFFSETS, FORMAT, \
    DEPTH = (256, 257, 258, 259, 262, 266, 270, 273, 274, 277, 278, 279, 282, 283, 317, 320, 322, 324, 339, 32997)
GREY, PALETTE = (0, 1), 3       # the photometric interpretations read: one stored sample a pixel, never a colour
DEFAULTS = {COMPRESSION: 1, PHOTOMETRIC: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1,
            DEPTH: 1}                                               # the value of a tag a page may leave out

Tags = dict[int, list[tuple[int, int, bytes]]]      # an IFD's entries by tag: (field type, count, value field)


class _Hyperstack:
    def __init__(self, io: IO, url: str, axes: str | None, colormap_is_lut: bool):
        self._io, self._url = io, url
        self._lut_said = colormap_is_lut            # the binding says that a ColorMap that turns is a display LUT
        self._luts: dict[tuple[int, int, bytes], str] = {}    # the ColorMaps looked at, by their field, in words
        self._shown = ""                            # page 0's ColorMap in words, where it is a palette page
        # several ranges in one call, where the harness has it; it takes no zip member
        self._many: Callable | None = None if "::" in url else getattr(io, "read_many", None)
        self._local: Path | None = None             # the whole file, where it cannot be read by range
        self._window: tuple[int, bytes] = (0, b"")  # the bytes last read for the file's structure, and where
        self.access = "chunk"                       # a read costs the rows it covers
        try:
            with io.open(url) as fh:
                self._size = fh.seek(0, 2)
        except NeedsFetch:      # a deflated zip member, a host that ignores Range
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
        has = f"page 0 is {ny} x {nx} {self.dtype}, stored raw" + (
            f", its values indices under {self._shown}" if self._shown else "")

        texts = [self._values(field).split(b"\0")[0].decode("utf-8", "replace")
                 for field in tags.get(DESCRIPTION, []) if field[0] == 2]
        header = next((_pairs(text) for text in texts if text.startswith("ImageJ=")), None)
        if header is None:
            raise ValueError(f"{url}: no ImageJ header: {NAME} takes what the pages are from the description "
                             "ImageJ writes into page 0 (ImageJ=1.53f / images=276 / channels=3 / frames=92), "
                             f"and this file's says {texts[0][:200] if texts else None!r} ({has}). An OME-TIFF, a "
                             "tifffile shaped TIFF and a plain multi-page TIFF state their pages another way and "
                             "are other readers'")
        file_axes, lengths, self._says = self._counted(header, has)
        self.axes = _named(url, axes, file_axes, lengths, self._says, has)
        self.shape: tuple[int, ...] = (*lengths, ny, nx)
        self._npages = int(np.prod(lengths, dtype=np.int64)) if lengths else 1
        spacing = self._calibration(tags, header)
        space = [axis for axis in self.axes if axis in "zyx"]
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: spacing[axis] for axis in space} if all(axis in spacing for axis in space) else None)

        self._tables: list[tuple[int, np.ndarray]] = [self._strips(tags, 0)]   # per page: rows a strip, offsets
        self._next = following                                                   # the next IFD, 0 behind the last
        frame = ny * nx * self._stored.itemsize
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
            raise ValueError(f"{url}: {self._says}, one page, and the file has more: another series, or a "
                             "description that is not the file's")
        # ImageJ and tifffile leave the IFDs of pages 1.. together behind every page's pixels, which is when what
        # follows the second IFD is too short to hold the other pages: they are read here, each compared with
        # page 0, and counted. IFDs that lie between the pages are walked only as far as a read needs.
        if following and self._size - following < (self._npages - 1) * frame:
            self._page(self._npages - 1)
        self._window = (0, b"")         # nothing but the offsets is held between the open and a read

    # -- bytes

    def _stage(self) -> None:
        """Take the file whole: it cannot be read in part."""
        self._local = self._io.fetch(self._url)
        self._size = self._local.stat().st_size
        self.access = "file"

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes [start, end) of each span, all at once where `io` can."""
        bodies: list[bytes | None] | None = None
        try:
            if self._local is None and self._many is not None:
                bodies = self._many([(self._url, start, end) for start, end in spans])
            elif self._local is None:
                with self._io.open(self._url) as fh:
                    bodies = [_span(fh, start, end) for start, end in spans]
        except NeedsFetch:      # a host that ignores Range says so at its first range request
            self._stage()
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
        """(rows, columns, bits, sample format) of a page of one stored sample a pixel, grey or the index of a
        palette, stored raw, top row first. Raises ValueError, with what the page is, for any other."""
        url = self._url

        def one(tag: int) -> int:
            values = self._whole(tags, tag)
            return -1 if values is None or len(values) == 0 else int(values[0])

        ny, nx, bits, kind, samples = one(LENGTH), one(WIDTH), one(BITS), one(FORMAT), one(SAMPLES)
        if ny < 1 or nx < 1:
            raise ValueError(f"{url}: page {page} states no size (ImageLength {ny}, ImageWidth {nx})")
        pixels = f"page {page} is {ny} x {nx}, {samples} sample(s) of {bits} bits (SampleFormat {kind})"
        # one stored sample a pixel is what is returned, under a grey photometric or as the index of a palette
        # (ImageJ's display LUT of an 8-bit image); colours of several samples are not one value a pixel
        palette = one(PHOTOMETRIC) == PALETTE
        if samples != 1 or one(DEPTH) != 1 or not (palette or one(PHOTOMETRIC) in GREY):
            photometric = PHOTOMETRICS.get(one(PHOTOMETRIC), one(PHOTOMETRIC))
            raise ValueError(f"{url}: {pixels}, photometric {photometric}, depth {one(DEPTH)}: {NAME} reads grey "
                             "and palette pages of y x pixels, one stored sample each")
        if kind not in KINDS or bits not in (8, 16, 32, 64) or (kind == 3 and bits == 8):
            raise ValueError(f"{url}: {pixels}: {NAME} reads whole numbers of 8 to 64 bits and floats of 16 to 64")
        if palette:
            shown = self._colormap(tags, page, pixels, bits if kind == 1 else 0)
            if page == 0:
                self._shown = shown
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

    def _colormap(self, tags: Tags, page: int, pixels: str, bits: int) -> str:
        """The ColorMap of a palette page in words. It is never applied: it is looked at to tell the display LUT
        of measured values (each of red, green and blue rises, falls or stays along the stored value) from a
        table of colours whose indices measure nothing. Raises ValueError for a page without a whole ColorMap,
        and for a ColorMap that turns unless the binding says it is a LUT. A ColorMap that several pages share
        (ImageJ writes one and points every page at it) is looked at once."""
        fields = tags.get(COLORMAP, [])
        if bits not in (8, 16) or not fields or fields[0][0] != 3 or fields[0][1] != 3 << bits:
            found = f"a ColorMap of {fields[0][1]} values of field type {fields[0][0]}" if fields else "no ColorMap"
            raise ValueError(f"{self._url}: {pixels}, photometric PALETTE with {found}: a palette page holds "
                             "unsigned indices of 8 or 16 bits and a ColorMap of 3 x 2^bits SHORTs")
        if fields[0] in self._luts:
            return self._luts[fields[0]]
        n = 1 << bits
        table = np.frombuffer(self._values(fields[0]), self._order + "H").reshape(3, n).astype(np.int64)

        def rgb(index: int) -> str:
            return f"{index} as rgb ({', '.join(str(int(v) >> 8) for v in table[:, index])})"

        steps = np.diff(table, axis=1)
        turns = [int(np.count_nonzero(np.diff(np.sign(s[s != 0])))) for s in steps]     # changes of direction
        shown = f"a ColorMap that shows stored {rgb(0)} and stored {rgb(n - 1)}"
        if not any(turns):
            shown += ", each of red, green and blue rising, falling or constant between them: a display LUT"
        elif self._lut_said:
            shown += ", which turns between them and is a display LUT by params.colormap_is_lut"
        else:
            some = sorted({0, 1, 2, 3, n // 8, n // 4, n // 2, 3 * n // 4, n - 2, n - 1})
            raise ValueError(
                f"{self._url}: {pixels}, photometric PALETTE: the values of page {page} are indices into a "
                f"ColorMap that is not one ramp. It shows stored {', '.join(rgb(i) for i in some)}; along the "
                f"stored value red changes direction {turns[0]} time(s), green {turns[1]}, blue {turns[2]}. "
                "Under a display LUT of one colour (ImageJ's Red, Green, Grays, an inverting LUT) each of them "
                "rises, falls or stays all the way, and the stored value is the measured one, which this reader "
                "returns. A ColorMap that turns is either a display LUT of several colours (Fire, Ice, a "
                "spectrum), under which the stored value is the measured one all the same, or the colour table "
                "of an indexed-colour picture (ImageJ's 8-bit Color, a converted GIF or RGB), whose stored "
                "values name table entries and measure nothing; the file does not say which. Set "
                "params.colormap_is_lut: true where the record says these pages are measured intensities or "
                "label ids shown through a LUT: the stored values are then returned as they are. The colours "
                "of an indexed-colour picture are another reader's")
        self._luts[fields[0]] = shown
        return shown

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

    def _counted(self, header: dict[str, str], has: str) -> tuple[str, list[int], str]:
        """What an ImageJ header says its pages count: the letters of the counts above 1 in page order (t, z, c;
        '?' for pages it counts under no name), their lengths, and the header in words."""

        def number(key: str) -> int:
            text = header.get(key, "1")
            if not text.isdigit() or int(text) < 1:
                raise ValueError(f"{self._url}: the ImageJ header says {key}={text!r}, not a count ({has})")
            return int(text)

        images = number("images")
        counts = [(axis, key, number(key)) for axis, key in COUNTS]
        named = {key: header[key] for key in ("images", "frames", "slices", "channels") if key in header}
        says = "the ImageJ header says " + (", ".join(f"{k}={v}" for k, v in named.items()) or "nothing of pages")
        if int(np.prod([n for _, _, n in counts], dtype=np.int64)) == images:
            kept = [(axis, key, n) for axis, key, n in counts if n > 1]
            if kept:
                says += (": its pages count " + " x ".join(f"{key}={n}" for _, key, n in kept)
                         + (f", {kept[-1][1]} fastest" if len(kept) > 1 else ""))
            return "".join(axis for axis, _, _ in kept), [n for _, _, n in kept], says
        if all(n == 1 for _, _, n in counts):       # images=N and no name for them
            return "?", [images], says + f": {images} pages under no name"
        product_ = " x ".join(f"{key} {n}" for _, key, n in counts)
        raise ValueError(f"{self._url}: {says}: {product_} are not the {images} images ({has}): the header does "
                         "not say what the pages are")

    def _calibration(self, tags: Tags, header: dict[str, str]) -> dict[str, float]:
        """nm per pixel along x, y and z, each where the ImageJ calibration states it: the resolution tags count
        pixels per `unit`, and `spacing` is the distance of the slices in it."""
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
        """The strips of page k, which must be a page like page 0. The IFDs are walked as far as page k, and the
        walk compares the number of pages with the one the header states when it gets to the last."""
        if self._run:
            rps, offsets = self._tables[0]
            return rps, offsets + k * self.shape[-2] * self.shape[-1] * self._stored.itemsize
        while len(self._tables) <= k:
            page = len(self._tables)
            if self._next == 0:
                raise ValueError(f"{self._url}: {self._says}, {self._npages} pages, and the file has {page}")
            tags, following = self._ifd(self._next, page)
            what = self._what(tags, page)
            if what != self._kind:
                raise ValueError(f"{self._url}: page {page} is {what[0]} x {what[1]} of {what[2]} bits, page 0 "
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are not the images "
                                 "of one hyperstack")
            self._tables.append(self._strips(tags, page))
            self._next = following
            if len(self._tables) == self._npages and following:
                raise ValueError(f"{self._url}: {self._says}, {self._npages} pages, and the file has more: "
                                 "another series, or a description that is not the file's")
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
        # each leading axis as the indices asked of it; an index keeps no axis in what is returned
        indices = [range(n)[p] if isinstance(p, slice) else [range(n)[operator.index(p)]]
                   for n, p in zip(lead, picks)]
        kept = tuple(len(r) for r, p in zip(indices, picks) if isinstance(p, slice))
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        rows = range(ny)[y] if isinstance(y, slice) else [range(ny)[operator.index(y)]]
        x = x if isinstance(x, slice) else range(nx)[operator.index(x)]
        pages = [int(np.ravel_multi_index(index, lead)) if lead else 0 for index in product(*indices)]
        if not pages or len(rows) == 0:
            block = np.empty((len(pages), len(rows), nx), self.dtype)
        else:
            lo, hi = min(rows), max(rows) + 1
            block = self._rows(pages, lo, hi)
            if list(rows) != list(range(lo, hi)):       # a step, or rows asked for backwards
                block = block[:, np.asarray(rows) - lo]
        block = block[:, :, x]
        block = block.reshape(kept + block.shape[1:])
        return block if isinstance(y, slice) else block.reshape(kept + block.shape[len(kept) + 1:])

    def _rows(self, pages: list[int], lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of each page, full width, as (pages, rows, columns): the rows' own bytes, asked for
        together, bytes that follow each other in the file as one span."""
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


def _pairs(text: str) -> dict[str, str]:
    """The key=value lines of an ImageJ description."""
    return {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in text.splitlines())
            if key.strip()}


def _named(url: str, given: str | None, file_axes: str, lengths: list[int], says: str, has: str) -> str:
    """The array's axes: the file's own, or `params.axes`, which names the same axes in the same order with
    other letters (one of t, z, c for each count of the header, then yx). Raises ValueError with what the file
    counts and every value that fits."""
    n = len(lengths)
    own = None if "?" in file_axes else file_axes + "yx"
    if given is None and own is not None:
        return own
    if (isinstance(given, str) and len(given) == n + 2 and given.endswith("yx") and len(set(given)) == n + 2
            and set(given[:-2]) <= set("tzc")):
        return given
    counted = ", ".join(f"{axis}={length}" for axis, length in zip(file_axes, lengths)) or "one page"
    choices = ", ".join(repr("".join(p) + "yx") for p in permutations("tzc", n))
    problem = "is needed" if given is None else f"{given!r} does not fit"
    raise ValueError(
        f"{url}: params.axes {problem}: {says} ({has}), so the file's axes before y and x are {counted}, in that "
        f"order" + (f", and without params.axes the array is {own!r}" if own else ", and the header does not say "
                                                                                 "what its pages are")
        + f". params.axes renames them and takes one letter of t, z, c for each, each once, then yx: {choices}. "
        "It reorders nothing: the first letter names the first axis. Which name is right comes from the record: "
        "slices that are the time points of a time-lapse are t")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one hyperstack, and got {len(src.urls)} urls: each file is its "
                         "own array, and a label is given the url of its own file")
    axes = src.params.get("axes")
    if axes is not None and not isinstance(axes, str):
        raise ValueError(f"{src.urls[0]}: params.axes is {axes!r}, not a string such as 'tcyx'")
    lut = src.params.get("colormap_is_lut", False)
    if not isinstance(lut, bool):
        raise ValueError(f"{src.urls[0]}: params.colormap_is_lut is {lut!r}, not true or false")
    return _Hyperstack(io, src.urls[0], axes, lut)
