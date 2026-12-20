"""A multi-page TIFF movie (one page per frame, uncompressed or PackBits) as one tyx array, read by range where
its IFDs lie together (an ImageJ stack) and from the whole file where they do not, and the ilastik tracking table
made on it as tyx instance points on the same grid. See README.md."""
from __future__ import annotations

import csv
import re
import struct
from pathlib import Path
from typing import BinaryIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BLOCK = 1 << 20          # io caches range reads in blocks of this size: the header is read in the same pieces
HEADER_BLOCKS = 16       # blocks the IFDs of a movie read by range may lie in (an ImageJ stack's lie in two or three)
LABELS_MAX = 8 << 20     # bytes of ImageJ metadata (the page labels) that are read for the check of the page order
TABLE_COLUMNS = ("frame", "trackId", "Center_of_the_object_0", "Center_of_the_object_1")
UNIT_NM = {"nm": 1.0, "micron": 1e3, "microns": 1e3, "um": 1e3, "\u00b5m": 1e3, "\u03bcm": 1e3, "mm": 1e6,
           "cm": 1e7, "inch": 2.54e7}
# TIFF field types: (struct letter, bytes); a rational is two longs
TYPES = {1: ("B", 1), 2: ("B", 1), 3: ("H", 2), 4: ("I", 4), 5: ("I", 4), 6: ("b", 1), 7: ("B", 1), 8: ("h", 2),
         9: ("i", 4), 10: ("i", 4), 13: ("I", 4), 16: ("Q", 8), 17: ("q", 8), 18: ("Q", 8)}
SAMPLES = {(1, 8): "u1", (1, 16): "u2", (1, 32): "u4", (2, 8): "i1", (2, 16): "i2", (2, 32): "i4", (3, 32): "f4",
           (3, 64): "f8"}


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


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


class _Spread(Exception):
    """The IFDs of a TIFF lie throughout the file: walking them by range would read all of it."""


class _Header:
    """A file's bytes by offset for the walk through its IFDs. Of a file read by range (`ranged`) each 1 MiB
    block is read once and held, and a walk that needs more than HEADER_BLOCKS of them raises _Spread; a file
    on disk is read where it is asked."""

    def __init__(self, fh: BinaryIO, size: int, name: str, ranged: bool):
        self.fh, self.size, self.name, self.ranged = fh, size, name, ranged
        self.limit: int | None = HEADER_BLOCKS      # lifted once the pages are found (`_Tiff`)
        self.blocks: dict[int, bytes] = {}

    def at(self, start: int, count: int) -> bytes:
        if start < 0 or count < 0 or start + count > self.size:
            raise ValueError(f"{self.name!r} is cut short or not a TIFF: its header points at bytes {start}.."
                             f"{start + count} of a file of {self.size}")
        if not self.ranged:
            self.fh.seek(start)
            got = self.fh.read(count)
            if len(got) != count:
                raise OSError(f"{self.name!r}: read {len(got)} of {count} bytes at {start}")
            return got
        parts = []
        for i in range(start // BLOCK, (start + max(count, 1) - 1) // BLOCK + 1):
            if i not in self.blocks:
                if self.limit is not None and len(self.blocks) >= self.limit:
                    raise _Spread()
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
    """The pages of a TIFF or BigTIFF: of one size and sample type, in strips, uncompressed or PackBits."""

    def __init__(self, fh: BinaryIO, name: str, ranged: bool):
        self.name = name
        size = fh.seek(0, 2)
        self.data = _Header(fh, size, name, ranged)
        if size < 16:
            raise ValueError(f"{name!r} is not a TIFF: it has {size} bytes")
        magic = self.data.at(0, 16)
        if magic[:2] not in (b"II", b"MM"):
            raise ValueError(f"{name!r} is not a TIFF: it starts with {magic[:4]!r}")
        self.order = "<" if magic[:2] == b"II" else ">"
        version = struct.unpack(self.order + "H", magic[2:4])[0]
        if version not in (42, 43):
            raise ValueError(f"{name!r} is not a TIFF: it starts with {magic[:4]!r}")
        self.big = version == 43
        first = struct.unpack(self.order + ("Q" if self.big else "I"), magic[8:16] if self.big else magic[4:8])[0]

        tags, following = self._ifd(first)
        self.tags = tags
        self.page = self._layout(tags, 0)
        self.description = bytes(self._values(tags[270])).split(b"\0")[0].decode("latin-1") if 270 in tags else ""
        same = ("shape", "dtype", "compression", "rows")
        self.strips: list[tuple[tuple[int, ...], tuple[int, ...]]] = [self.page["strips"]]
        seen = {first}
        while following:
            if following in seen:
                raise ValueError(f"{name!r}: the IFD at {following} is linked twice")
            seen.add(following)
            tags, link = self._ifd(following)
            page = self._layout(tags, len(self.strips))
            if any(page[k] != self.page[k] for k in same):
                raise ValueError(
                    f"{name!r}: page {len(self.strips)} is " + ", ".join(f"{k} {page[k]}" for k in same)
                    + " and page 0 " + ", ".join(f"{k} {self.page[k]}" for k in same)
                    + ": the pages of a movie are of one size, type and layout")
            self.strips.append(page["strips"])
            following = link
        self.data.limit = None      # the pages are found: what the first IFD points at may be read
        self.compression: int = self.page["compression"]
        self.rows: int = self.page["rows"]
        self.shape: tuple[int, int] = self.page["shape"]
        self.dtype = np.dtype(self.page["dtype"]).newbyteorder(self.order)
        self.frame_bytes = self.shape[0] * self.shape[1] * self.dtype.itemsize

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
        """What one page is: shape, sample type, compression, rows per strip and where its strips lie. The
        strips of an uncompressed page must follow one another, so that its pixels are one run of bytes."""
        where = f"{self.name!r} page {index}"
        if 256 not in tags or 257 not in tags or 273 not in tags:
            raise ValueError(f"{where}: no ImageWidth, ImageLength or StripOffsets (a tiled page?): this reader "
                             "takes pages stored in strips")
        width, height = self._one(tags, 256, 0), self._one(tags, 257, 0)
        compression, samples = self._one(tags, 259, 1), self._one(tags, 277, 1)
        bits, kind = self._one(tags, 258, 1), self._one(tags, 339, 1)
        if compression not in (1, 32773) or self._one(tags, 317, 1) != 1:
            raise ValueError(f"{where}: TIFF compression {compression}, predictor {self._one(tags, 317, 1)}: this "
                             "reader takes uncompressed (1) and PackBits (32773) pages without a predictor")
        if samples != 1:
            raise ValueError(f"{where} has {samples} samples per pixel: this reader takes pages of one sample")
        if (kind, bits) not in SAMPLES:
            raise ValueError(f"{where}: samples of {bits} bits and SampleFormat {kind}: this reader takes "
                             "8, 16 and 32 bit integers and 32 and 64 bit floats")
        if self._one(tags, 266, 1) != 1:
            raise ValueError(f"{where}: FillOrder {self._one(tags, 266, 1)}")
        dtype = SAMPLES[(kind, bits)]
        rows = min(self._one(tags, 278, height), height)
        offsets = self._values(tags[273])
        counts = self._values(tags[279]) if 279 in tags else ()
        if rows < 1 or len(offsets) != -(-height // rows) or (len(counts) != len(offsets)
                                                               and (compression != 1 or len(offsets) > 1)):
            raise ValueError(f"{where}: {len(offsets)} strip offsets and {len(counts)} byte counts for "
                             f"{height} rows in strips of {rows}")
        if compression == 1 and any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
            raise ValueError(f"{where}: its {len(offsets)} uncompressed strips do not lie one after another")
        return {"shape": (height, width), "dtype": dtype, "compression": compression, "rows": rows,
                "strips": (offsets, counts)}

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
        an image that was never calibrated, with a unit typed in."""
        unit = UNIT_NM.get(self.imagej().get("unit", "").strip().lower())
        if unit is None or 282 not in self.tags or 283 not in self.tags:
            return None
        (xn, xd), (yn, yd) = self._values(self.tags[282])[:2], self._values(self.tags[283])[:2]
        if not (xn and xd and yn and yd) or (xn == xd and yn == yd):
            return None
        return {"y": yd / yn * unit, "x": xd / xn * unit}


def _frames(tiff: _Tiff, are_frames: bool) -> list[tuple[tuple[int, ...], tuple[int, ...]]]:
    """The strips of every frame, in the order the frames were taken: the page order, where the file says that
    its pages are frames, or the binding (`pages_are_frames`) or the table made on the movie does."""
    name, meta, labels = tiff.name, tiff.imagej(), tiff.labels()
    strips = tiff.strips

    def count(key: str) -> int:
        try:
            return max(int(meta.get(key, "1")), 1)
        except ValueError:
            return 1

    images, channels, slices, frames = count("images"), count("channels"), count("slices"), count("frames")
    says = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames", "spacing", "finterval")
                     if k in meta) or "no ImageJ header"
    if len(strips) == 1 and images > 1 and tiff.compression == 1:
        # ImageJ's own reading of a stack it wrote with one IFD (a file over 4 GB): the images follow the first
        start = strips[0][0][0]
        strips = [((start + i * tiff.frame_bytes,), (tiff.frame_bytes,)) for i in range(images)]
    elif meta and images != len(strips):
        raise ValueError(f"{name!r}: ImageJ header {says}, and the file has {len(strips)} pages")
    if tiff.compression == 1:
        last = max(offsets[0] for offsets, _ in strips) + tiff.frame_bytes
    else:
        last = max(offset + count for offsets, counts in strips for offset, count in zip(offsets, counts))
    if last > tiff.data.size:
        raise ValueError(f"{name!r} is cut short: a page ends at byte {last} of {tiff.data.size}")
    n = len(strips)
    if channels > 1 or (slices > 1 and frames > 1):
        raise ValueError(f"{name!r} is an ImageJ hyperstack ({says}): its {n} pages are not the frames of one "
                         "channel and plane, and this reader takes a movie with one page per frame")
    told = labels[:3]
    if n > 1 and frames != n and not are_frames:
        raise ValueError(
            f"{name!r} has {n} pages and does not say that they are frames ({says}"
            + (f"; page labels {told!r}, ..." if told else "") + "). Set params.pages_are_frames: true where the "
            "record says that the stack is a time-lapse (its pages are then the frames, in page order), with the "
            "reason in the binding; a stack of z planes is not this reader's")
    # the page order is the frame order: ImageJ writes the planes of a stack in order, and where the pages carry
    # labels with a position (t:3/1700, slice:14) those must agree
    if len(labels) == n and n > 1:
        times = [re.search(r"(?:^|\s)t:(\d+)/\d+", text) for text in labels]
        numbers = [re.fullmatch(r"\s*slice:(\d+)\s*", text) for text in labels]
        if all(times) and [int(m.group(1)) for m in times] != list(range(1, n + 1)):
            wrong = next(i for i, m in enumerate(times) if int(m.group(1)) != i + 1)
            raise ValueError(f"{name!r}: page {wrong} is labelled {labels[wrong]!r}: the pages are not in the "
                             "order of their frames")
        if all(numbers) and any(int(a.group(1)) >= int(b.group(1)) for a, b in zip(numbers, numbers[1:])):
            wrong = next(i for i, (a, b) in enumerate(zip(numbers, numbers[1:]))
                         if int(a.group(1)) >= int(b.group(1)))
            raise ValueError(f"{name!r}: pages {wrong} and {wrong + 1} are labelled {labels[wrong]!r} and "
                             f"{labels[wrong + 1]!r}: the pages are not in the order they were taken")
    return strips


def _indices(region: dict, axis: str, extent: int) -> np.ndarray:
    """The indices a region asks for along an axis: a 0-d array for an index, 1-d for a slice (all when absent)."""
    return np.arange(extent)[region.get(axis, slice(None))]


class _Movie:
    """The movie: every page a frame. Read by range (`whole` false: a read costs the rows of the frame that the
    box touches, the strips that hold them where the pages are PackBits), or from the file taken whole."""

    axes: str = "tyx"

    def __init__(self, fh: BinaryIO, tiff: _Tiff, strips: list[tuple[tuple[int, ...], tuple[int, ...]]],
                 whole: bool):
        self.fh, self.name, self.strips = fh, tiff.name, strips
        self.packed, self.rows = tiff.compression != 1, tiff.rows
        self.access: str = "file" if whole else "chunk"
        self.stored = tiff.dtype
        self.dtype: np.dtype = tiff.dtype.newbyteorder("=")
        self.shape: tuple[int, ...] = (len(strips), *tiff.shape)
        self.voxel_size_nm: dict[str, float] | None = tiff.pixel_nm()

    def _bytes(self, start: int, count: int, t: int) -> bytes:
        self.fh.seek(start)
        raw = self.fh.read(count)
        if len(raw) != count:
            raise OSError(f"{self.name!r}: read {len(raw)} of {count} bytes of frame {t}")
        return raw

    def _frame(self, t: int, ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
        height, width = self.shape[1:]
        if ys.size == 0 or xs.size == 0:
            return np.zeros((*ys.shape, *xs.shape), self.dtype)
        low, high = int(ys.min()), int(ys.max()) + 1
        row = width * self.stored.itemsize
        offsets, counts = self.strips[t]
        if not self.packed:     # one run of bytes: the rows asked for
            raw = self._bytes(offsets[0] + low * row, (high - low) * row, t)
        else:                   # the strips that hold the rows, each unpacked whole
            first, last = low // self.rows, (high - 1) // self.rows
            parts = []
            for i in range(first, last + 1):
                part = bytes(imagecodecs.packbits_decode(self._bytes(offsets[i], counts[i], t)))
                want = (min((i + 1) * self.rows, height) - i * self.rows) * row
                if len(part) != want:
                    raise ValueError(f"{self.name!r}: strip {i} of frame {t} unpacks to {len(part)} bytes, "
                                     f"not {want}")
                parts.append(part)
            raw, low = b"".join(parts), first * self.rows
        rows = np.frombuffer(raw, self.stored).reshape(-1, width)
        return rows[ys - low][..., xs].astype(self.dtype)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))
        if ts.ndim == 0:
            return self._frame(int(ts), ys, xs)
        return np.stack([self._frame(int(t), ys, xs) for t in ts]) if ts.size else \
            np.zeros((0, *ys.shape, *xs.shape), self.dtype)


class _Tracks:
    """The table's tracked objects as points on the movie's grid: frame t holds, at each object's centre pixel,
    its trackId. The table is fetched and read at the first read, whole: it has no index of its frames."""

    axes: str = "tyx"
    access: str = "plane"       # the table is held once read, so a plane costs no bytes: the harness may search it
    voxel_size_nm: dict[str, float] | None

    def __init__(self, io: IO, url: str, movie: _Movie):
        self.io, self.url, self.name, self.movie = io, url, _name(url), movie.name
        self.shape: tuple[int, ...] = movie.shape
        self.dtype: np.dtype = np.dtype("uint32")
        self.voxel_size_nm = movie.voxel_size_nm
        self.points: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None

    def _load(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(first row of each frame, rows, columns, ids) of the tracked rows, sorted by frame."""
        frames, height, width = self.shape
        texts: list[list[str]] = [[] for _ in TABLE_COLUMNS]
        with open(self.io.fetch(self.url), newline="", encoding="utf-8-sig", errors="replace") as f:
            reader = csv.reader(f)
            at = _columns(next(reader, []), self.name)
            for line, row in enumerate(reader, start=2):
                if not row:
                    continue
                if len(row) <= max(at):
                    raise ValueError(f"{self.name!r} line {line} has {len(row)} fields, fewer than its header")
                for k, i in enumerate(at):
                    texts[k].append(row[i])
        columns = []
        for column, values in zip(TABLE_COLUMNS, texts):
            try:
                numbers = np.array(values, dtype=np.float64)
            except ValueError as e:
                raise ValueError(f"{self.name!r}: column {column!r} holds a value that is not a number ({e})") from e
            if not np.all(np.isfinite(numbers)):
                bad = int(np.flatnonzero(~np.isfinite(numbers))[0])
                raise ValueError(f"{self.name!r} line {bad + 2}: column {column!r} is {values[bad]!r}")
            columns.append(numbers)
        frame, track, x, y = columns
        for column, numbers in (("frame", frame), ("trackId", track)):
            if np.any(numbers != np.floor(numbers)):
                bad = int(np.flatnonzero(numbers != np.floor(numbers))[0])
                raise ValueError(f"{self.name!r} line {bad + 2}: {column} {numbers[bad]} is not a whole number")
        if frame.size == 0:
            raise ValueError(f"{self.name!r} has no rows")
        if frame.min() < 0 or frame.max() != frames - 1:
            raise ValueError(
                f"{self.name!r} has rows at frames {int(frame.min())}..{int(frame.max())} and the movie "
                f"{self.movie!r} has frames 0..{frames - 1}: the table's frame is the movie's page, counted from "
                "0, so its last frame is the movie's last page; this table is of another movie, or of a part of "
                "this one")
        has = np.bincount(frame.astype(np.int64), minlength=frames)
        if not np.all(has):
            raise ValueError(f"{self.name!r} has no row at {int((has == 0).sum())} of the movie's {frames} frames "
                             f"({_runs(np.flatnonzero(has == 0).tolist())}): a frame without rows would read as a "
                             "frame without nuclei, which the table does not say")
        col, row = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
        outside = (col < 0) | (col >= width) | (row < 0) | (row >= height)
        if outside.any():
            bad = int(np.flatnonzero(outside)[0])
            raise ValueError(
                f"{self.name!r}: {int(outside.sum())} rows have their centre outside the movie's {width}x{height} "
                f"frame (line {bad + 2}: frame {int(frame[bad])}, Center_of_the_object {x[bad]:g}, {y[bad]:g}): "
                "the table is not of this movie")
        tracked = track >= 1            # ilastik gives an object it assigned to no track the trackId -1
        if track.max() > np.iinfo(np.uint32).max:
            raise ValueError(f"{self.name!r}: trackId {track.max():g} does not fit the label's uint32")
        frame, track = frame[tracked].astype(np.int64), track[tracked].astype(np.int64)
        col, row = col[tracked], row[tracked]
        order = np.argsort(frame, kind="stable")
        frame, track, col, row = frame[order], track[order], col[order], row[order]
        for what, key in (("trackId", track), ("centre pixel", row * width + col)):
            pair = np.stack([frame, key], axis=1)
            _, first, times = np.unique(pair, axis=0, return_index=True, return_counts=True)
            if np.any(times > 1):
                bad = int(first[times > 1].min())
                raise ValueError(
                    f"{self.name!r}: {int((times > 1).sum())} times two rows of one frame have the same {what} "
                    f"(frame {int(frame[bad])}, trackId {int(track[bad])}, centre {int(col[bad])}, "
                    f"{int(row[bad])}): a track is one object a frame, and a pixel holds one id")
        starts = np.searchsorted(frame, np.arange(frames + 1))
        return starts, row, col, track.astype(np.uint32)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self.points is None:
            self.points = self._load()
        starts, row, col, track = self.points
        ts, ys, xs = (_indices(region, axis, n) for axis, n in zip(self.axes, self.shape))

        def plane(t: int) -> np.ndarray:
            full = np.zeros(self.shape[1:], self.dtype)
            rows = slice(starts[t], starts[t + 1])
            full[row[rows], col[rows]] = track[rows]
            return full[ys][..., xs]

        if ts.ndim == 0:
            return plane(int(ts))
        return np.stack([plane(int(t)) for t in ts]) if ts.size else np.zeros((0, *ys.shape, *xs.shape), self.dtype)


def _columns(header: list[str], name: str) -> list[int]:
    """Where the columns this reader takes lie in the table's header line."""
    names = [h.strip() for h in header]
    missing = [c for c in TABLE_COLUMNS if c not in names]
    if missing:
        raise ValueError(
            f"{name!r} is not an ilastik tracking table this reader takes: its first line has no column "
            f"{', '.join(missing)} (needed: {', '.join(TABLE_COLUMNS)}). It has {len(names)} columns: "
            f"{', '.join(names[:60])}{', ...' if len(names) > 60 else ''}")
    return [names.index(c) for c in TABLE_COLUMNS]


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) not in (1, 2):
        raise ValueError(f"urls are one movie (the raw), or a tracking table and the movie it was made on (the "
                         f"label): got {len(urls)} ({', '.join(_name(u) for u in urls[:6])})")
    handles = [io.open(u) for u in urls]
    starts = []
    for fh in handles:
        fh.seek(0)
        starts.append(fh.read(4))
    movies = [i for i, s in enumerate(starts) if s in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")]
    if len(movies) != 1:
        raise ValueError(
            f"urls must hold exactly one TIFF movie, and {len(movies)} of them start as a TIFF does ("
            + ", ".join(f"{_name(u)}: {s!r}" for u, s in zip(urls, starts)) + "); the raw is the movie alone, "
            "a label the table and its movie")
    m = movies[0]
    name = _name(urls[m])
    try:
        fh, whole = handles[m], False
        tiff = _Tiff(fh, name, ranged=True)
    except _Spread:
        # an IFD after every page: the pages can be found only by going through the file, so it is taken whole
        fh, whole = open(io.fetch(urls[m]), "rb"), True
        tiff = _Tiff(fh, name, ranged=False)
    # a tracking table says of its movie that the pages are frames: it has a row for each
    are_frames = bool(src.params.get("pages_are_frames")) or len(urls) == 2
    movie = _Movie(fh, tiff, _frames(tiff, are_frames), whole)
    if len(urls) == 1:
        return movie
    table = handles[1 - m]
    table.seek(0)
    head = table.read(BLOCK)
    line = head.split(b"\n", 1)[0] if b"\n" in head else b""
    _columns(next(csv.reader([line.decode("utf-8-sig", errors="replace").rstrip("\r")]), []), _name(urls[1 - m]))
    return _Tracks(io, urls[1 - m], movie)
