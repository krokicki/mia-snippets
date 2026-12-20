"""An ImageJ TIFF stack whose pages are the frames of a time-lapse as one tyx array, read by range, and the
headerless ID, x, y, t tables of tracked cells made on it (btrack object coordinates) as tyx instance points on
the same grid. See README.md."""
from __future__ import annotations

import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BLOCK = 1 << 20          # io caches range reads in blocks of this size: the header is read in the same pieces
HEADER_BLOCKS = 16       # blocks the IFDs and page labels of a stack may lie in (an ImageJ stack's lie in two or three)
LABELS_MAX = 8 << 20     # bytes of ImageJ metadata (the page labels) that are read for the order of the frames
MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
# a page label as Micro-Manager names the image it saved: img_channel001_position012_time000000046_z000.tif
PAGE_LABEL = re.compile(r"channel(\d+)_position(\d+)_time(\d+)_z(\d+)")
UNIT_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "mm": 1e6,
           "cm": 1e7, "inch": 2.54e7}
# TIFF field types: (struct letter, bytes); a rational is two longs
TYPES = {1: ("B", 1), 2: ("B", 1), 3: ("H", 2), 4: ("I", 4), 5: ("I", 4), 6: ("b", 1), 7: ("B", 1), 8: ("h", 2),
         9: ("i", 4), 10: ("i", 4), 13: ("I", 4), 16: ("Q", 8), 17: ("q", 8), 18: ("Q", 8)}
SAMPLES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
           (3, 64): "f8"}


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _runs(numbers: list[int], most: int = 8) -> str:
    """Sorted whole numbers as runs: 0..3, 7, 9..12."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    texts = [str(a) if a == b else f"{a}..{b}" for a, b in runs]
    return ", ".join(texts[:most]) + (f", ... ({len(texts)} runs)" if len(texts) > most else "")


class _Header:
    """A file's bytes by offset for the walk through its IFDs: each 1 MiB block is read once and held. A walk
    that needs more than HEADER_BLOCKS of them is of a file whose IFDs lie throughout it, which is refused."""

    def __init__(self, fh: BinaryIO, size: int, name: str):
        self.fh, self.size, self.name = fh, size, name
        self.blocks: dict[int, bytes] = {}

    def at(self, start: int, count: int) -> bytes:
        if start < 0 or count < 0 or start + count > self.size:
            raise ValueError(f"{self.name!r} is cut short or not a TIFF: its header points at bytes {start}.."
                             f"{start + count} of a file of {self.size}")
        parts = []
        for i in range(start // BLOCK, (start + max(count, 1) - 1) // BLOCK + 1):
            if i not in self.blocks:
                if len(self.blocks) >= HEADER_BLOCKS:
                    raise ValueError(
                        f"{self.name!r}: its IFDs lie throughout the file (more than {HEADER_BLOCKS} MiB of it "
                        "would be read to find the pages). This reader reads by range a stack whose IFDs lie "
                        "together, as ImageJ writes them")
                self.fh.seek(i * BLOCK)
                want = min(BLOCK, self.size - i * BLOCK)
                got = self.fh.read(want)
                if len(got) != want:
                    raise OSError(f"{self.name!r}: read {len(got)} of {want} bytes at {i * BLOCK}")
                self.blocks[i] = got
            parts.append(self.blocks[i])
        skip = start - (start // BLOCK) * BLOCK
        return b"".join(parts)[skip:skip + count]


class _Tiff:
    """The pages of a TIFF or BigTIFF: uncompressed, of one sample, one size and one sample type, each page one
    run of bytes."""

    def __init__(self, fh: BinaryIO, name: str):
        self.name = name
        size = fh.seek(0, 2)
        self.data = _Header(fh, size, name)
        if size < 16:
            raise ValueError(f"{name!r} is not a TIFF: it has {size} bytes")
        magic = self.data.at(0, 16)
        if magic[:4] not in MAGIC:
            raise ValueError(f"{name!r} is not a TIFF: it starts with {magic[:4]!r}")
        self.order = "<" if magic[:2] == b"II" else ">"
        self.big = struct.unpack(self.order + "H", magic[2:4])[0] == 43
        first = struct.unpack(self.order + ("Q" if self.big else "I"), magic[8:16] if self.big else magic[4:8])[0]

        tags, following = self._ifd(first)
        self.tags = tags
        self.page = self._layout(tags, 0)
        self.description = bytes(self._values(tags[270])).split(b"\0")[0].decode("latin-1") if 270 in tags else ""
        self.starts: list[int] = [self.page["start"]]       # where each page's pixels begin
        seen = {first}
        while following:
            if following in seen:
                raise ValueError(f"{name!r}: the IFD at {following} is linked twice")
            seen.add(following)
            tags, following = self._ifd(following)
            page = self._layout(tags, len(self.starts))
            if (page["shape"], page["dtype"]) != (self.page["shape"], self.page["dtype"]):
                raise ValueError(
                    f"{name!r}: page {len(self.starts)} is {page['shape']} {page['dtype']} and page 0 "
                    f"{self.page['shape']} {self.page['dtype']}: the pages of a movie are of one size and type")
            self.starts.append(page["start"])
        self.shape: tuple[int, int] = self.page["shape"]
        self.dtype = np.dtype(self.page["dtype"]).newbyteorder(self.order)
        self.frame_bytes = self.shape[0] * self.shape[1] * self.dtype.itemsize
        if max(self.starts) + self.frame_bytes > size:
            raise ValueError(f"{name!r} is cut short: a page ends at byte {max(self.starts) + self.frame_bytes} "
                             f"of {size}")

    def _ifd(self, offset: int) -> tuple[dict[int, tuple[int, int, bytes]], int]:
        """The entries of the IFD at `offset` as {tag: (type, count, value field)}, and the next IFD's offset."""
        o = self.order
        count_size, entry, field, link = (8, 20, 8, "Q") if self.big else (2, 12, 4, "I")
        n = struct.unpack(o + ("Q" if self.big else "H"), self.data.at(offset, count_size))[0]
        if n > 4096:
            raise ValueError(f"{self.name!r}: an IFD of {n} entries at {offset}: not a TIFF this reader takes")
        body = self.data.at(offset + count_size, n * entry + field)
        tags = {}
        for i in range(n):
            tag, kind = struct.unpack(o + "HH", body[i * entry:i * entry + 4])
            count = struct.unpack(o + link, body[i * entry + 4:i * entry + 4 + field])[0]
            tags[tag] = (kind, count, body[i * entry + 4 + field:(i + 1) * entry])
        return tags, struct.unpack(o + link, body[n * entry:])[0]

    def _values(self, entry: tuple[int, int, bytes], most: int = 1 << 22) -> tuple[int, ...]:
        """An entry's values as whole numbers (a rational as numerator, denominator; text as its bytes)."""
        kind, count, field = entry
        if kind not in TYPES:
            raise ValueError(f"{self.name!r}: a TIFF field of type {kind}")
        letter, width = TYPES[kind]
        n = count * (2 if kind in (5, 10) else 1)
        if n * width > most:
            raise ValueError(f"{self.name!r}: a TIFF field of {n * width} bytes")
        if n * width <= len(field):
            raw = field[:n * width]
        else:
            raw = self.data.at(struct.unpack(self.order + ("Q" if self.big else "I"), field)[0], n * width)
        return struct.unpack(f"{self.order}{n}{letter}", raw)

    def _one(self, tags: dict[int, tuple[int, int, bytes]], tag: int, default: int) -> int:
        return self._values(tags[tag])[0] if tag in tags else default

    def _layout(self, tags: dict[int, tuple[int, int, bytes]], index: int) -> dict:
        """What one page is: shape, sample type and where its pixels begin. Its strips must follow one another,
        so that the page is one run of bytes and a row is found by its number."""
        where = f"{self.name!r} page {index}"
        if 256 not in tags or 257 not in tags or 273 not in tags:
            raise ValueError(f"{where}: no ImageWidth, ImageLength or StripOffsets (a tiled page?): this reader "
                             "takes pages stored in strips")
        width, height = self._one(tags, 256, 0), self._one(tags, 257, 0)
        compression, samples = self._one(tags, 259, 1), self._one(tags, 277, 1)
        bits, kind = self._one(tags, 258, 1), self._one(tags, 339, 1)
        if compression != 1:
            raise ValueError(f"{where}: TIFF compression {compression}: this reader takes uncompressed pages (1), "
                             "of which it reads the rows a box touches")
        if samples != 1:
            raise ValueError(f"{where} has {samples} samples per pixel: this reader takes pages of one sample")
        if (kind, bits) not in SAMPLES:
            raise ValueError(f"{where}: samples of {bits} bits and SampleFormat {kind}: this reader takes "
                             "8, 16 and 32 bit integers and 32 and 64 bit floats")
        if self._one(tags, 266, 1) != 1:
            raise ValueError(f"{where}: FillOrder {self._one(tags, 266, 1)}")
        if width < 1 or height < 1:
            raise ValueError(f"{where}: {width} columns by {height} rows")
        size = width * height * (bits // 8)
        rows = min(self._one(tags, 278, height), height)
        offsets = self._values(tags[273])
        counts = self._values(tags[279]) if 279 in tags else ((size,) if len(offsets) == 1 else ())
        if rows < 1 or len(offsets) != -(-height // rows) or len(counts) != len(offsets):
            raise ValueError(f"{where}: {len(offsets)} strip offsets and {len(counts)} byte counts for "
                             f"{height} rows in strips of {rows}")
        if any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)) or sum(counts) != size:
            raise ValueError(f"{where}: its {len(offsets)} strips hold {sum(counts)} bytes for {size} of pixels, "
                             "or do not lie one after another")
        return {"shape": (height, width), "dtype": SAMPLES[(kind, bits)], "start": offsets[0]}

    def imagej(self) -> dict[str, str]:
        """The first page's ImageJ description as {key: value}; empty for a TIFF that ImageJ did not write."""
        if not self.description.startswith("ImageJ="):
            return {}
        return dict(line.split("=", 1) for line in self.description.splitlines() if "=" in line)

    def labels(self) -> list[str]:
        """The page labels ImageJ keeps in its metadata tags (50838, 50839); [] where there are none."""
        try:
            counts = self._values(self.tags[50838])
            blob = bytes(self._values(self.tags[50839], LABELS_MAX))
            head = blob[:counts[0]]
            if struct.unpack(self.order + "I", head[:4])[0] != 0x494A494A:      # "IJIJ"
                return []
            labels, at, k = [], counts[0], 1
            for j in range((len(head) - 4) // 8):
                kind, n = struct.unpack(self.order + "II", head[4 + 8 * j:12 + 8 * j])
                for _ in range(n):
                    if kind == 0x6C61626C:                                       # "labl"
                        labels.append(blob[at:at + counts[k]].decode("utf-16-be" if self.order == ">"
                                                                     else "utf-16-le"))
                    at, k = at + counts[k], k + 1
            return labels
        except (KeyError, IndexError, ValueError, struct.error):   # optional metadata: none that can be read
            return []

    def pixel_nm(self) -> dict[str, float] | None:
        """The pixel size as ImageJ reads it: 1 / X- and YResolution in the description's unit. None where the
        file states no unit of length, and where it states exactly one pixel per unit: ImageJ's pixel width of
        an image that was never calibrated."""
        unit = UNIT_NM.get(self.imagej().get("unit", "").strip().lower())
        if unit is None or 282 not in self.tags or 283 not in self.tags:
            return None
        (xn, xd), (yn, yd) = self._values(self.tags[282])[:2], self._values(self.tags[283])[:2]
        if not (xn and xd and yn and yd) or (xn == xd and yn == yd):
            return None
        return {"y": yd / yn * unit, "x": xd / xn * unit}


def _taken(tiff: _Tiff, are_frames: bool) -> list[int] | None:
    """Checks that the pages of the stack are the frames of one time-lapse, in the order they were taken, which
    the file must say (ImageJ frames=N, or page labels that number the times), or the binding
    (`pages_are_frames`). Returns the time number each page's label gives it, None where the labels give none."""
    name, meta, labels, n = tiff.name, tiff.imagej(), tiff.labels(), len(tiff.starts)

    def count(key: str) -> int:
        try:
            return max(int(meta.get(key, "1")), 1)
        except ValueError:
            return 1

    images, channels, slices, frames = count("images"), count("channels"), count("slices"), count("frames")
    says = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames", "spacing", "finterval")
                     if k in meta) or "no ImageJ header"
    if meta and images != n:
        raise ValueError(f"{name!r}: ImageJ header {says}, and the file has {n} pages (a stack over 4 GB that "
                         "ImageJ wrote behind one IFD is not read by this reader)")
    if channels > 1 or (slices > 1 and frames > 1):
        raise ValueError(f"{name!r} is an ImageJ hyperstack ({says}): its {n} pages are not the frames of one "
                         "channel and plane, and this reader takes a movie with one page per frame")
    told = f"page labels {labels[:2]!r} ... {labels[-1]!r}" if len(labels) > 2 else f"page labels {labels!r}"
    found = [PAGE_LABEL.search(text) for text in labels]
    times = None
    if len(labels) == n and all(found):
        channel, position, planes = ({int(m.group(g)) for m in found} for g in (1, 2, 4))
        if len(channel) > 1 or len(position) > 1 or len(planes) > 1:
            raise ValueError(
                f"{name!r}: its page labels name {len(channel)} channels, {len(position)} positions and "
                f"{len(planes)} z planes ({told}): the pages are not the frames of one channel, position and "
                "plane, and this reader takes a movie with one page per frame")
        times = [int(m.group(3)) for m in found]
        wrong = next((i for i in range(n - 1) if times[i] >= times[i + 1]), None)
        if wrong is not None:
            raise ValueError(f"{name!r}: pages {wrong} and {wrong + 1} are labelled {labels[wrong]!r} and "
                             f"{labels[wrong + 1]!r}: the pages are not in the order they were taken, and this "
                             "reader takes the order of the frames from the page order")
    if n > 1 and frames != n and times is None and not are_frames:
        raise ValueError(
            f"{name!r} has {n} pages and does not say that they are frames ({says}; {told}). Set "
            "params.pages_are_frames: true where the record says that the stack is a time-lapse (its pages are "
            "then the frames, in page order), with the reason in the binding; a stack of z planes is not this "
            "reader's")
    return times


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent)."""
    return np.arange(extent)[region.get(axis, slice(None))]


class _Movie:
    """The movie: frame t is page t. A read costs the rows of that page that the box touches."""

    axes: str = "tyx"
    access: str = "chunk"

    def __init__(self, fh: BinaryIO, tiff: _Tiff, times: list[int] | None):
        self.fh, self.name, self.starts, self.times = fh, tiff.name, tiff.starts, times
        self.stored = tiff.dtype
        self.dtype: np.dtype = tiff.dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (len(tiff.starts), *tiff.shape)
        self.voxel_size_nm: dict[str, float] | None = tiff.pixel_nm()

    def _frame(self, t: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        width = self.shape[2]
        if ys.size == 0 or xs.size == 0:
            return np.zeros((*ys.shape, *xs.shape), self.dtype)
        low, high = int(ys.min()), int(ys.max()) + 1
        row = width * self.stored.itemsize
        self.fh.seek(self.starts[t] + low * row)
        raw = self.fh.read((high - low) * row)
        if len(raw) != (high - low) * row:
            raise OSError(f"{self.name!r}: read {len(raw)} of {(high - low) * row} bytes of frame {t}")
        rows = np.frombuffer(raw, self.stored).reshape(-1, width)
        return rows[ys - low][..., xs].astype(self.dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))
        if ts.ndim == 0:
            return self._frame(int(ts), ys, xs)
        return np.stack([self._frame(int(t), ys, xs) for t in ts]) if ts.size else \
            np.zeros((0, *ys.shape, *xs.shape), self.dtype)


class _Points:
    """The tables' rows as points on the movie's grid: frame t holds, at the pixel nearest each row of that t,
    the row's ID. The tables are fetched and read at the first read, whole: they have no index of their frames."""

    axes: str = "tyx"
    access: str = "plane"       # the tables are held once read, so a plane costs no bytes: the harness may search it

    def __init__(self, io: IO, urls: list[str], movie: _Movie):
        self.io, self.urls, self.movie = io, urls, movie
        self.shape: tuple[int, ...] = movie.shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm: dict[str, float] | None = movie.voxel_size_nm
        self.points: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _table(self, url: str) -> np.ndarray:
        """One table's rows as (n, 4) numbers: ID, x, y, t."""
        name = _name(url)
        text = self.io.fetch(url).read_bytes().decode("utf-8-sig", errors="replace")
        rows = []
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            fields = line.split("\t")
            try:
                values = [float(f) for f in fields]
            except ValueError:
                values = []
            if len(fields) != 4 or len(values) != 4 or not np.all(np.isfinite(values)):
                raise ValueError(
                    f"{name!r} line {number} is {line[:120]!r}: this reader takes a table without a header line "
                    "whose rows are four tab-separated numbers, ID, x, y, t")
            rows.append(values)
        if not rows:
            raise ValueError(f"{name!r} has no rows")
        return np.array(rows, dtype=np.float64)

    def _load(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(first row of each frame, rows, columns, ids) of the tables' rows, sorted by frame."""
        frames, height, width = self.shape
        names = [_name(u) for u in self.urls]
        tables = [self._table(u) for u in self.urls]
        table = np.concatenate([np.full(len(t), i) for i, t in enumerate(tables)])
        ident, x, y, frame = np.concatenate(tables).T

        def where(i: int) -> str:
            return (f"{names[table[i]]!r}, row {i - int(np.searchsorted(table, table[i])) + 1} of its rows: "
                    f"ID {ident[i]:g}, x {x[i]:g}, y {y[i]:g}, t {frame[i]:g}")

        for column, numbers, least in (("ID", ident, 1), ("t", frame, 0)):
            bad = (numbers != np.floor(numbers)) | (numbers < least)
            if bad.any():
                raise ValueError(f"{int(bad.sum())} rows have {column} that is not a whole number from {least} "
                                 f"({where(int(np.flatnonzero(bad)[0]))}): column 1 is the ID that marks the "
                                 "cell, 0 being the label's background, and column 4 the frame")
        if ident.max() > np.iinfo(np.uint32).max:
            raise ValueError(f"ID {ident.max():g} does not fit the label's uint32")
        if frame.max() >= frames:
            numbered = ""
            if self.movie.times is not None:
                times = self.movie.times
                numbered = (f"; the movie's page labels number its pages {times[0]}..{times[-1]} by the time they "
                            f"were taken, {times[-1] - times[0] + 1 - len(times)} numbers skipped")
            raise ValueError(
                f"the tables have rows at t {int(frame.min())}..{int(frame.max())} and the movie {self.movie.name!r} "
                f"has frames 0..{frames - 1}{numbered}: this reader takes t as the movie's page, counted from 0 "
                f"({where(int(np.argmax(frame)))}); these tables are of another movie, or count another t")
        # x runs down the frame and y along it: the tables' x is the row, their y the column (README)
        row, col = np.floor(x + 0.5).astype(np.int64), np.floor(y + 0.5).astype(np.int64)
        outside = (row < 0) | (row >= height) | (col < 0) | (col >= width)
        if outside.any():
            raise ValueError(
                f"{int(outside.sum())} rows lie outside the movie's frame of {height} rows by {width} columns: "
                f"the tables' x (the row) spans {x.min():g}..{x.max():g} and their y (the column) "
                f"{y.min():g}..{y.max():g} ({where(int(np.flatnonzero(outside)[0]))}); these tables are not of "
                f"the movie {self.movie.name!r}")
        ident, frame = ident.astype(np.int64), frame.astype(np.int64)
        # an ID is one cell in every table: one that two tables use would mark two cells as one
        pairs = np.unique(np.stack([ident, table], axis=1), axis=0)
        shared = pairs[:-1, 0] == pairs[1:, 0]
        if shared.any():
            i = int(np.flatnonzero(shared)[0])
            raise ValueError(
                f"IDs used by more than one table: {int(np.unique(pairs[:-1, 0][shared]).size)} (ID "
                f"{int(pairs[i, 0])} by {names[pairs[i, 1]]!r} and {names[pairs[i + 1, 1]]!r}). The tables number "
                "their cells each for itself, so their rows cannot be marked as one label; bind each table as a "
                "label of its own")
        order = np.argsort(frame, kind="stable")
        for what, key in (("ID", ident), ("pixel", row * width + col)):
            pair = np.stack([frame[order], key[order]], axis=1)
            _, first, times = np.unique(pair, axis=0, return_index=True, return_counts=True)
            if np.any(times > 1):
                raise ValueError(
                    f"{int((times > 1).sum())} times two rows of one frame have the same {what} "
                    f"({where(int(order[first[times > 1].min()]))}): a cell is at one place in a frame, and a "
                    "pixel holds one ID")
        frame, row, col, ident = frame[order], row[order], col[order], ident[order]
        return np.searchsorted(frame, np.arange(frames + 1)), row, col, ident.astype(np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self.points is None:
            self.points = self._load()
        starts, row, col, ident = self.points
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))

        def plane(t: int) -> np.ndarray:
            full = np.zeros(self.shape[1:], self.dtype)
            rows = slice(starts[t], starts[t + 1])
            full[row[rows], col[rows]] = ident[rows]
            return full[ys][..., xs]

        if ts.ndim == 0:
            return plane(int(ts))
        return np.stack([plane(int(t)) for t in ts]) if ts.size else np.zeros((0, *ys.shape, *xs.shape), self.dtype)


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    movies: list[tuple[str, BinaryIO]] = []
    tables: list[str] = []
    began: list[str] = []
    for url in urls:
        try:
            fh = io.open(url)
        except NeedsFetch:          # a deflated zip member: not a movie that is read by range
            tables.append(url)
            began.append(f"{_name(url)}: a deflated zip member")
            continue
        fh.seek(0)
        start = fh.read(4)
        began.append(f"{_name(url)}: {start!r}")
        if start in MAGIC:
            movies.append((url, fh))
        else:
            tables.append(url)
    if len(movies) != 1:
        raise ValueError(
            f"urls must hold exactly one TIFF movie that is read by range, and {len(movies)} of the {len(urls)} "
            f"start as a TIFF does ({'; '.join(began[:8])}{'; ...' if len(began) > 8 else ''}). The raw is the "
            "movie alone; a label is the tables (a glob of zip members or single urls) and the movie they were "
            "made on")
    url, fh = movies[0]
    tiff = _Tiff(fh, _name(url))
    movie = _Movie(fh, tiff, _taken(tiff, bool(src.params.get("pages_are_frames"))))
    return _Points(io, tables, movie) if tables else movie
