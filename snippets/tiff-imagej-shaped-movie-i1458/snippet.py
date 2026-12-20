"""One multi-page TIFF at an http URL whose pages are the frames of a movie, as one array with a t axis (tyx),
every frame in it, read by range and never staged. Two writers' files, told apart by page 0's description:

- an ImageJ stack (`ImageJ=1.54p / images=61 / frames=61 / finterval=3`, either byte order): the header names
  what the pages are (frames, slices, channels), so the file states its own axes;
- a tifffile 'shaped' TIFF (`{"shape": [61, 2304, 2304]}`): the description names no axes, so the binding does
  (`axes: tyx`).

Frame i is page i of the file, the i-th IFD of its chain: the pages count the axes before y and x with the
last one fastest (ImageJ: t, z, c; tifffile: the stated shape's order). Nothing is sorted and nothing is taken
from a name. Where an ImageJ file labels its pages with their times (`c:2/2 t:1/61` ... `t:61/61`), the labels
must count up with the frames.

Opening costs the first block of the file (the first IFD, its description, ImageJ's page labels) and, where the
other pages' IFDs lie together behind the pixels, as both writers leave them, the end of the file: every IFD is
read then, and the number of pages must be the one the header states. A read asks for the rows it covers, by
range, at the offsets the page's own IFD gives.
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

NAME = "tiff-imagej-shaped-movie-i1458"
WINDOW = 1 << 20                          # bytes asked for where an IFD is not in what was last read
LEADING = "tzc"                           # what the pages of a file may count, ImageJ's order: c fastest
OLD_SHAPE = re.compile(r"shape=\(([\d, ]+)\)")       # the shaped description of tifffile before 2018
LABEL_TIME = re.compile(r"(?:^|[\s;,])t:(\d+)/\d+")  # ImageJ's label of a hyperstack page: 'c:2/2 t:17/61'
# TIFF field types: bytes per value and, for the whole numbers, the struct letter
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
WHOLE = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 13: "I", 16: "Q", 17: "q", 18: "Q"}
KINDS = {1: "u", 2: "i", 3: "f"}          # SampleFormat
COMPRESSIONS = {1: "none", 5: "LZW", 6: "JPEG", 7: "JPEG", 8: "deflate", 32773: "PackBits", 32946: "deflate",
                34925: "LZMA", 50000: "zstd"}
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE", 5: "SEPARATED", 6: "YCBCR"}
UNITS_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,
            "mm": 1e6, "cm": 1e7, "m": 1e9}          # ImageJ's unit= of the calibration
# what a page is, by tag: its default where the tag may be absent
WIDTH, LENGTH, BITS, COMPRESSION, PHOTOMETRIC, FILL_ORDER, DESCRIPTION, OFFSETS, ORIENTATION, SAMPLES, \
    ROWS_PER_STRIP, COUNTS, X_RESOLUTION, Y_RESOLUTION, SOFTWARE, PREDICTOR, TILE_WIDTH, TILE_OFFSETS, FORMAT, \
    DEPTH, IJ_COUNTS, IJ_DATA = (256, 257, 258, 259, 262, 266, 270, 273, 274, 277, 278, 279, 282, 283, 305, 317,
                                 322, 324, 339, 32997, 50838, 50839)
DEFAULTS = {COMPRESSION: 1, PHOTOMETRIC: 1, FILL_ORDER: 1, ORIENTATION: 1, SAMPLES: 1, PREDICTOR: 1, FORMAT: 1,
            DEPTH: 1}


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

        texts = self._text(tags, DESCRIPTION)
        imagej = next((_pairs(text) for text in texts if text.startswith("ImageJ=")), None)
        times: list[int] | None = None
        if imagej is not None:
            lead, said, firm, says = self._imagej(imagej, has)
            times = _times(self._labels(tags), int(np.prod(lead, dtype=np.int64)) if lead else 1)
            if said is None and times is not None and all(b > a for a, b in zip(times, times[1:])):
                said, firm = "t", True          # pages the header leaves unnamed, labelled t:1/N, t:2/N, ...
                says += f", and its page labels number the times {times[0]} to {times[-1]}"
            spacing = self._calibration(tags, imagej)
        else:
            lead, said, says = self._stated(tags, texts, has)
            firm, spacing = False, {}       # a shaped description states no pixel size
        self.axes = _axes(url, axes, lead, said, firm, says, has)
        self.shape: tuple[int, ...] = (*lead, *(1,) * (len(self.axes) - len(lead) - 2), ny, nx)
        self._lead = tuple(self.shape[:-2])
        self._npages = int(np.prod(lead, dtype=np.int64)) if lead else 1
        self._says = says
        space = [axis for axis in self.axes if axis in "zyx"]
        self.voxel_size_nm: dict[str, float] | None = (
            {axis: spacing[axis] for axis in space} if all(axis in spacing for axis in space) else None)
        if times is not None and "t" in self.axes and self._npages > 1:
            self._ordered(times)

        self._tables: list[tuple[int, np.ndarray]] = [self._strips(tags, 0)]   # per page: rows a strip, offsets
        self._next = following                                                   # the next IFD, 0 behind the last
        frame = ny * nx * self._stored.itemsize
        # ImageJ writes a stack that no 32-bit offset reaches the end of with one IFD, the pages one behind the
        # other from page 0's offset: such a file has no other IFD to read
        self._run = imagej is not None and following == 0 and self._npages > 1
        if self._run:
            rps, offsets = self._tables[0]
            start = int(offsets[0])
            if len(offsets) > 1 and np.any(np.diff(offsets) != rps * nx * self._stored.itemsize):
                raise ValueError(f"{url}: {says}, the file has one IFD and page 0's strips do not follow each "
                                 "other: where the other pages lie is not stated")
            if start + self._npages * frame > self._size:
                raise ValueError(f"{url}: {says}, the file has one IFD, and {self._npages} pages of {frame} "
                                 f"bytes from offset {start} pass the file's {self._size} bytes: it is cut short")
        elif (self._npages == 1) != (following == 0):
            raise ValueError(f"{url}: {says}, {self._npages} page(s), and the file has "
                             f"{'more' if following else 'one'}")
        # both writers leave the IFDs of pages 1.. together behind every page's pixels, which is when what
        # follows the second IFD is too short to hold the other pages: they are then the end of the file, read
        # here, and the pages are counted. IFDs that lie between the pages are walked only as far as a read needs.
        self._together = following > 0 and self._size - following < (self._npages - 1) * frame
        if self._together:
            self._page(self._npages - 1)
        self._window = (0, b"")         # nothing but the offsets is held between the open and a read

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
        # a colour table beside grey pixels (ImageJ's display LUT under MINISBLACK) changes no value; pixels that
        # are indices into one (PALETTE) or colours are not grey values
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

    def _imagej(self, header: dict[str, str], has: str) -> tuple[list[int], str | None, bool, str]:
        """What an ImageJ header says its pages are: the lengths before y and x (t, z, c, those above 1), their
        letters (None where it gives a number of images and no name for them), whether a binding may name them
        otherwise, and the header in words."""

        def number(key: str, default: int) -> int:
            text = header.get(key)
            if text is None:
                return default
            if not text.isdigit() or int(text) < 1:
                raise ValueError(f"{self._url}: the ImageJ header says {key}={text!r}, not a count ({has})")
            return int(text)

        frames, slices, channels = number("frames", 1), number("slices", 1), number("channels", 1)
        images = number("images", 1)
        named = {key: header[key] for key in ("images", "frames", "slices", "channels") if key in header}
        says = "the ImageJ header says " + (", ".join(f"{k}={v}" for k, v in named.items()) or "nothing of pages")
        if frames * slices * channels == images:
            dims = [(axis, n) for axis, n in zip(LEADING, (frames, slices, channels)) if n > 1]
            # a lone slices=N is how ImageJ keeps a stack whose axis nobody set: a binding may say it is time.
            # frames=N or channels=N was set, and several of them are a hyperstack
            return [n for _, n in dims], "".join(axis for axis, _ in dims), [axis for axis, _ in dims] != ["z"], says
        if frames == slices == channels == 1:
            return [images], None, False, says
        raise ValueError(f"{self._url}: {says}: frames x slices x channels is {frames * slices * channels}, not "
                         f"the {images} images ({has}): the header does not say what the pages are")

    def _labels(self, tags: dict) -> list[str]:
        """The page labels of ImageJ's metadata (tags 50838 and 50839), [] where the file has none."""
        counts = self._whole(tags, IJ_COUNTS)
        if counts is None or len(counts) == 0 or IJ_DATA not in tags:
            return []
        data = self._values(tags[IJ_DATA][0])
        size = int(counts[0])           # of the header: a magic number, then (type, count) for each kind of entry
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

    def _calibration(self, tags: dict, header: dict[str, str]) -> dict[str, float]:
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

    def _stated(self, tags: dict, texts: list[str], has: str) -> tuple[list[int], str | None, str]:
        """The lengths before y and x that tifffile's shaped description states, the axes when it names them,
        and the description in words. Raises ValueError, with what the file says instead, for a file that has
        neither that nor an ImageJ header."""
        ny, nx = self._kind[0], self._kind[1]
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
                says = f"the shaped description states shape {shape}"
                if tuple(shape[-2:]) != (ny, nx):
                    raise ValueError(f"{self._url}: {says} and {has}: the shape does not end in the page's rows "
                                     f"and columns. {NAME} reads grey pages of y x pixels")
                named = meta.get("axes") if isinstance(meta, dict) else None
                named = named.lower() if isinstance(named, str) else None
                fits = (named is not None and len(named) == len(shape) and named.endswith("yx")
                        and len(set(named)) == len(named) and set(named[:-2]) <= set(LEADING))
                return shape[:-2], named[:-2] if fits else None, says + (f" with axes {named!r}" if fits else "")
        said = texts[0][:200] if texts else None
        software = (self._text(tags, SOFTWARE) or [None])[0]
        raise ValueError(f"{self._url}: neither an ImageJ header nor a shaped description: {NAME} takes the "
                         "frames of a movie from page 0's description, ImageJ's (ImageJ=... images=N frames=N) "
                         f"or the one tifffile writes with an array ({{\"shape\": [t, y, x]}}), and this file's "
                         f"says {said!r} (software {software!r}; {has}). An OME or Micro-Manager TIFF states its "
                         "axes another way and is another reader's")

    def _ordered(self, times: list[int]) -> None:
        """ImageJ's page labels name each page's time: every page of a frame must have one time, and the times
        must count up with the frames. Raises ValueError otherwise: the page order is then not the time order."""
        frame = np.unravel_index(np.arange(self._npages), self._lead)[self.axes.index("t")]
        of: dict[int, int] = {}
        for page, (t, time) in enumerate(zip(frame.tolist(), times)):
            if of.setdefault(t, time) != time or (t > 0 and of[t - 1] >= time):
                raise ValueError(f"{self._url}: {self._says}, and the page labels do not count the times up with "
                                 f"the frames: page {page}, frame {t} of axes {self.axes!r}, is labelled time "
                                 f"{time} (the pages' times: {times[:8]}...). The page order is not shown to be "
                                 "the order the frames were taken in")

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
                                 f"{self._kind[0]} x {self._kind[1]} {self.dtype}: the pages are not frames of "
                                 "one movie")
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
        lead, (ny, nx) = self._lead, self.shape[-2:]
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


def _times(labels: list[str], pages: int) -> list[int] | None:
    """The time each page's label names ('c:2/2 t:17/61' is 17), where every page has such a label."""
    found = [LABEL_TIME.search(label) for label in labels]
    if len(labels) != pages or not all(found):
        return None
    return [int(match[1]) for match in found]


def _axes(url: str, given: str | None, lead: list[int], said: str | None, firm: bool, says: str, has: str) -> str:
    """The array's axes: those the file states for its pages, else `params.axes`. `params.axes` has one letter
    for each length before y and x, y and x last; a file of one page also takes leading axes, each of length 1.
    Where the file names its pages itself (`firm`) the param may only say the same. Raises ValueError with what
    the file states and the values that fit."""

    def fits(axes: object, numbers: int) -> bool:
        return (isinstance(axes, str) and len(axes) == numbers + 2 and axes.endswith("yx")
                and len(set(axes)) == len(axes) and set(axes[:-2]) <= set(LEADING))

    n = len(lead)
    if n > len(LEADING):
        raise ValueError(f"{url}: {says}: {n} numbers before y and x, and an array has at most t, z and c there "
                         f"({has})")
    if given is None and said is not None:
        return said + "yx"
    stated = f"{says}, {' x '.join(map(str, lead)) or 'one'} page(s); {has}"
    if given is not None and firm and n and given != said + "yx":
        raise ValueError(f"{url}: params.axes {given!r} does not fit: {stated}: the file's own axes are "
                         f"{said + 'yx'!r}, and the binding needs no axes for it")
    if given is not None and (fits(given, n) or (n == 0 and any(fits(given, k) for k in (1, 2, 3)))):
        return given
    if n:
        choices = " or ".join(repr("".join(p) + "yx") for p in permutations(LEADING, n))
        takes = (f"one letter of 'tczyx' for each of the {n + 2} numbers, each once, with y and x last, the axes "
                 f"of a page: {choices}")
    else:
        takes = ("'yx', or 'yx' behind axes of length 1 for a file of one page: 'tyx' (a movie of one frame), "
                 "'zyx', 'cyx', 'tzyx'")
    problem = "is needed" if given is None else f"{given!r} does not fit"
    raise ValueError(f"{url}: params.axes {problem}: {stated}, and the file does not say what its pages are. "
                     f"It takes {takes}. Which it is comes from the record: pages that are the frames of a movie "
                     "are t")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, one movie, and got {len(src.urls)} urls: each file is its own "
                         "array, and a label is given the url of its own file")
    axes = src.params.get("axes")
    if axes is not None and not isinstance(axes, str):
        raise ValueError(f"{src.urls[0]}: params.axes is {axes!r}, not a string such as 'tyx'")
    return _Movie(io, src.urls[0], axes)
