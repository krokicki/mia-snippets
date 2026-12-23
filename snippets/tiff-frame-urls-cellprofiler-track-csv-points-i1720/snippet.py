"""A 2D time series kept as one single-page grey TIFF per frame at plain urls, as ONE array with a t axis (tyx),
and the tracked cells of a CellProfiler object table (.csv) of that series as points on the same tyx grid.

The urls decide what is read. Frame files only: the raw. One `.csv` and the frame files: the label.

The frames are ordered by the last number in their file names, compared as a number. They are named either one
by one (urls or globs), or, for a host that lists nothing (raw.githubusercontent.com), by the url of the first
frame and `frames: N`: the snippet counts that number up, N files in all.

The table has one row per cell and frame: ImageNumber (the frame, from 1, in frame order), ObjectNumber (the cell
within that frame), Location_Center_X / _Y (pixels, a pixel's centre at its index) and the link to the cell's
parent in an earlier frame, TrackObjects_ParentImageNumber_<n> / TrackObjects_ParentObjectNumber_<n>. Each row
marks one pixel with its track id (`ids: track`, the default) or its ObjectNumber (`ids: object`).
"""
from __future__ import annotations

import csv
import math
import re
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, BudgetExceeded, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("track", "object")
NM_PER_UNIT = {2: 25_400_000.0, 3: 10_000_000.0}      # TIFF ResolutionUnit: inch, centimetre


# ---------------------------------------------------------------------------------------------------------------
# the frame files and their order


def _name(url: str) -> str:
    """The file name of a url or of a zip member."""
    tail = url.split("::")[-1]
    if "::" not in url:
        tail = tail.split("?")[0].split("#")[0]
    return tail.rstrip("/").rsplit("/", 1)[-1]


def _is_table(url: str) -> bool:
    return _name(url).lower().endswith(".csv")


def _number_at(url: str) -> tuple[int, int] | None:
    """Where the frame number lies in the url: the last run of digits of the file name, its extension left out."""
    name = _name(url)
    at = url.rfind(name)
    stem = name.rsplit(".", 1)[0] if "." in name else name
    runs = list(re.finditer(r"\d+", stem))
    if not runs:
        return None
    return at + runs[-1].start(), at + runs[-1].end()


def _listed(items: list[str], most: int = 6) -> str:
    shown = ", ".join(items[:most])
    return shown if len(items) <= most else f"{shown}, ... ({len(items)} in all)"


def _ordered(files: list[str], frames: int | None) -> list[str]:
    """The frame urls in the order of their numbers."""
    if not files:
        raise ValueError("the urls name no frame file: give the frames' TIFF files (every url, a glob, or the first "
                         "frame's url with `frames: N`), and for a label the one .csv table before or after them")
    if frames is not None:
        if isinstance(frames, bool) or not isinstance(frames, int) or frames < 1:
            raise ValueError(f"frames: {frames!r} is not a count; give the number of frames of the series, 1 or more")
        if len(files) != 1:
            raise ValueError(f"frames: {frames} counts the files up from ONE url, the first frame's, and the urls "
                             f"name {len(files)} frame files ({_listed([_name(u) for u in files])}). Give the first "
                             "frame's url alone, or leave `frames` out and the series is the files named")
        url = files[0]
        span = _number_at(url)
        if span is None:
            raise ValueError(f"frames: {frames} counts up the last number in the file name, and {_name(url)!r} "
                             "holds no number")
        a, b = span
        first, width = int(url[a:b]), b - a
        return [url[:a] + str(first + k).zfill(width) + url[b:] for k in range(frames)]
    if len(files) == 1:
        raise ValueError(f"the urls name one frame file, {_name(files[0])!r}, and a series is every frame. Give "
                         "every frame's url or a glob over them; where the host lists nothing, give this url as the "
                         "first frame and `frames: N`, the number of frames (the record's count; a label's table "
                         "says it too, its highest ImageNumber), and the snippet counts the last number in the "
                         "name up. A series of one frame is `frames: 1`")
    numbered: list[tuple[int, str]] = []
    patterns: dict[tuple[str, str], list[str]] = {}
    for url in files:
        span = _number_at(url)
        name = _name(url)
        if span is None:
            raise ValueError(f"{name!r} holds no number: the frames are ordered by the last number in their names")
        a, b = span
        at = url.rfind(name)
        patterns.setdefault((name[:a - at], name[b - at:]), []).append(name)
        numbered.append((int(url[a:b]), url))
    if len(patterns) > 1:
        offered = "; ".join(f"{head}#{tail} ({len(names)} files, e.g. {names[0]!r})"
                            for (head, tail), names in sorted(patterns.items()))
        raise ValueError("the frame files are named after several patterns (# the last number of a name): "
                         f"{offered}. One array is one series: give the files of one pattern")
    numbered.sort()
    twice = sorted({n for i, (n, _) in enumerate(numbered) if i and numbered[i - 1][0] == n})
    if twice:
        raise ValueError(f"several files carry the frame number {_listed([str(n) for n in twice])} "
                         f"({_listed([_name(u) for n, u in numbered if n in twice])}): nothing says their order")
    return [url for _, url in numbered]


# ---------------------------------------------------------------------------------------------------------------
# one frame


class _Layout(NamedTuple):
    height: int
    width: int
    dtype: np.dtype                 # native byte order
    byteorder: str                  # of the file: '<' or '>'
    offset: int | None              # where the pixels lie raw in one run, row after row; None: decode the page
    resolution: tuple[float, float, int]    # XResolution, YResolution (pixels per unit), ResolutionUnit

    def offer(self) -> str:
        return f"{self.height} x {self.width} {self.dtype}"


def _ratio(page: tifffile.TiffPage, tag: str) -> float:
    entry = page.tags.get(tag)
    if entry is None:
        return 0.0
    value = entry.value
    try:
        if isinstance(value, tuple):
            return float(value[0]) / float(value[1]) if value[1] else 0.0
        return float(value)
    except (TypeError, ValueError, IndexError):
        return 0.0


def _raw_offset(page: tifffile.TiffPage, height: int, width: int) -> int | None:
    """The offset of the pixel data where it can be read by rows: uncompressed strips that follow each other
    without a gap and hold exactly height x width samples of whole bytes."""
    if page.compression != 1 or page.is_tiled or page.fillorder != 1 or page.predictor != 1:
        return None
    if page.bitspersample not in (8, 16, 32, 64) or not page.dataoffsets:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts
    if len(offsets) != len(counts) or any(offsets[i] + counts[i] != offsets[i + 1] for i in range(len(offsets) - 1)):
        return None
    if sum(counts) != height * width * (page.bitspersample // 8):
        return None
    return int(offsets[0])


def _layout(tif: tifffile.TiffFile, url: str) -> _Layout:
    """What one frame file holds, refused when it is not one grey page."""
    page = tif.pages[0]
    says = (f"{len(tif.pages)} page(s), the first {'x'.join(str(n) for n in page.shape)} {page.dtype}, "
            f"{page.samplesperpixel} sample(s) per pixel, photometric {page.photometric.name}")
    if len(tif.pages) != 1 or page.samplesperpixel != 1 or len(page.shape) != 2 or page.photometric.name != "MINISBLACK":
        raise ValueError(f"{url} holds {says}. This snippet reads a frame that is one grey page (one sample per "
                         "pixel, MINISBLACK): a stack, an RGB or a palette frame is another reader's")
    dtype = np.dtype(page.dtype).newbyteorder("=")
    if dtype.kind not in "uif":
        raise ValueError(f"{url} holds {says}: not whole or real numbers")
    height, width = (int(n) for n in page.shape)
    unit = page.tags.get("ResolutionUnit")
    resolution = (_ratio(page, "XResolution"), _ratio(page, "YResolution"), int(unit.value) if unit is not None else 2)
    return _Layout(height, width, dtype, tif.byteorder, _raw_offset(page, height, width), resolution)


def _asked(region: dict[str, int | slice], axes: str, shape: tuple[int, ...]) -> list[np.ndarray]:
    """The indices asked for on each axis, as numpy takes them (IndexError when out of range)."""
    unknown = sorted(set(region) - set(axes))
    if unknown:
        raise ValueError(f"the region names the axes {unknown}; the array has {axes!r}")
    return [np.arange(n)[region.get(a, slice(None))] for a, n in zip(axes, shape)]


class _Frames:
    """The raw: frame t is the file with the t-th lowest number."""
    axes = "tyx"

    def __init__(self, io: IO, urls: list[str], counted: bool):
        self._io = io
        self.urls = urls
        self._layouts: dict[int, _Layout] = {}
        self._staged = False        # the first frame could not be read by range and was staged whole
        first = self._header(0)
        self.shape = (len(urls), first.height, first.width)
        self.dtype = first.dtype
        # by rows where the pixels lie raw in the file; a frame that has to be decoded or staged costs its file
        self.access = "chunk" if first.offset is not None and not self._staged else "plane"
        x, y, unit = first.resolution
        self.voxel_size_nm = ({"y": NM_PER_UNIT[unit] / y, "x": NM_PER_UNIT[unit] / x}
                              if unit in NM_PER_UNIT and x > 0 and y > 0 else None)
        if counted and len(urls) > 1:
            self._there(len(urls) - 1)

    def _open(self, k: int) -> BinaryIO | None:
        try:
            return self._io.open(self.urls[k])
        except NeedsFetch:
            return None

    def _there(self, k: int) -> None:
        """The last file of a series counted up by `frames` is asked for (its size, no pixels), so that a count
        past the series' end fails at open and names the file."""
        try:
            fh = self._open(k)
            if fh is not None:
                fh.close()
        except (HostNotAllowed, BudgetExceeded):
            raise
        except Exception as e:
            raise FileNotFoundError(
                f"frames: {len(self.urls)} counts the files {_name(self.urls[0])} .. {_name(self.urls[k])}, and the "
                f"last one cannot be opened ({type(e).__name__}: {e}). Give the number of frames the series has "
                "(the record's count, or the highest ImageNumber of its table), and as url its first frame") from e

    def _tiff(self, k: int) -> tifffile.TiffFile:
        url = self.urls[k]
        fh = self._open(k)
        try:
            if fh is None:          # a deflated zip member, or a server without Range: the file whole
                if k == 0:
                    self._staged = True
                return tifffile.TiffFile(self._io.fetch(url))
            return tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            if fh is not None:
                fh.close()
            raise ValueError(f"{url} is not a TIFF file ({e}); give urls that name the frames' TIFF files only "
                             "(and, for a label, the one .csv table)") from None

    def _header(self, k: int) -> _Layout:
        """The layout of frame k, checked against the first frame's."""
        if k in self._layouts:
            return self._layouts[k]
        with self._tiff(k) as tif:
            layout = _layout(tif, self.urls[k])
        first = self._layouts.get(0)
        if first is not None and (layout.height, layout.width, layout.dtype) != first[:3]:
            raise ValueError(f"{self.urls[k]} is {layout.offer()} and the first frame {self.urls[0]} is "
                             f"{first.offer()}: the frames of one series agree, since an array has one shape and "
                             "dtype. Give the frames of one series, one array per series")
        self._layouts[k] = layout
        return layout

    def _rows(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of frame k."""
        layout = self._header(k)
        if layout.offset is not None:
            fh = self._open(k)
            if fh is not None:
                stored = layout.dtype.newbyteorder(layout.byteorder)
                row = layout.width * stored.itemsize
                with fh:            # whole rows: the transport reads 1 MiB blocks, so columns would save nothing
                    fh.seek(layout.offset + y0 * row)
                    buf = fh.read((y1 - y0) * row)
                if len(buf) != (y1 - y0) * row:
                    raise ValueError(f"{self.urls[k]}: the file ends inside its pixel data")
                return np.frombuffer(buf, stored).reshape(y1 - y0, layout.width)[:, x0:x1].astype(layout.dtype)
        with self._tiff(k) as tif:
            return np.asarray(tif.pages[0].asarray())[y0:y1, x0:x1].astype(layout.dtype, copy=False)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        asked = _asked(region, self.axes, self.shape)
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.empty((len(ts), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, k in enumerate(ts.tolist()):         # the harness asks for one frame a read
                out[i] = self._rows(k, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


# ---------------------------------------------------------------------------------------------------------------
# the table


def _whole(cells: list[str], column: str, url: str) -> np.ndarray:
    """A column of whole numbers (CellProfiler writes some as '3' and some as '3.0')."""
    try:
        values = np.array(cells, dtype=np.float64)
    except ValueError:
        bad = next(c for c in cells if not re.fullmatch(r"\s*[-+]?\d+(\.0*)?\s*", c))
        raise ValueError(f"{url}: column {column} holds {bad!r}, which is not a whole number") from None
    if not (np.isfinite(values).all() and (values == np.floor(values)).all()):
        bad = next(c for c, v in zip(cells, values.tolist()) if not (math.isfinite(v) and v == math.floor(v)))
        raise ValueError(f"{url}: column {column} holds {bad!r}, which is not a whole number")
    return values.astype(np.int64)


def _real(cells: list[str], column: str, url: str) -> np.ndarray:
    try:
        values = np.array(cells, dtype=np.float64)
    except ValueError:
        values = np.array([math.nan])
    if not np.isfinite(values).all():
        raise ValueError(f"{url}: column {column} holds cells that are not numbers (an object without a position); "
                         "every row of the table is to be a cell with its centre")
    return values


def _parent_columns(header: list[str], url: str) -> tuple[str, str]:
    """The two columns of CellProfiler's TrackObjects that link a cell to its parent; their names end with the
    module's setting (TrackObjects_ParentImageNumber_50)."""
    found = []
    for stem in ("TrackObjects_ParentImageNumber", "TrackObjects_ParentObjectNumber"):
        names = [h for h in header if h == stem or h.startswith(stem + "_")]
        if len(names) != 1:
            tracked = [h for h in header if h.startswith("TrackObjects_")]
            raise ValueError(f"{url}: ids: track follows a cell through the columns {stem}[_<n>], and the table "
                             f"has {len(names)} of them ({names}); its TrackObjects columns are {tracked or 'none'}. "
                             "`ids: object` marks each cell with its ObjectNumber and needs no link")
        found.append(names[0])
    return found[0], found[1]


def _track_ids(image: np.ndarray, number: np.ndarray, parent_image: np.ndarray, parent_number: np.ndarray,
               url: str) -> np.ndarray:
    """One id per cell from its birth to its division. Rows are in the order of (ImageNumber, ObjectNumber). A
    row continues its parent's track when it is that parent's only child; a row without a parent (0, 0), and each
    child of a parent that has several (a division), starts a track, numbered from 1 in row order."""
    place = {key: i for i, key in enumerate(zip(image.tolist(), number.tolist()))}
    parent = np.full(len(image), -1, np.int64)
    children = np.zeros(len(image), np.int64)
    for i, (pi, pn) in enumerate(zip(parent_image.tolist(), parent_number.tolist())):
        if pi == 0 and pn == 0:
            continue
        j = place.get((pi, pn))
        if j is None or pi >= image[i]:
            what = "is no row of the table" if j is None else "is not an earlier image"
            raise ValueError(f"{url}: the cell ImageNumber {image[i]}, ObjectNumber {number[i]} names the parent "
                             f"ImageNumber {pi}, ObjectNumber {pn}, which {what}; `ids: object` reads no links")
        parent[i] = j
        children[j] += 1
    ids = np.zeros(len(image), np.int64)
    tracks = 0
    for i, j in enumerate(parent.tolist()):         # a parent lies in an earlier image, so before its children
        if j >= 0 and children[j] == 1:
            ids[i] = ids[j]
        else:
            tracks += 1
            ids[i] = tracks
    return ids


class _Table(NamedTuple):
    starts: np.ndarray      # frame t holds the rows starts[t]:starts[t + 1]
    rows: np.ndarray        # the pixel of each cell
    cols: np.ndarray
    ids: np.ndarray


def _table(io: IO, url: str, ids: str, frames: int, height: int, width: int) -> _Table:
    with open(io.fetch(url), newline="", encoding="utf-8-sig") as f:
        lines = csv.reader(f)
        header = [h.strip() for h in next(lines, [])]
        body = [line for line in lines if line]
    needed = ["ImageNumber", "ObjectNumber", "Location_Center_X", "Location_Center_Y"]
    missing = [name for name in needed if name not in header]
    if missing or len(set(header)) != len(header):
        raise ValueError(f"{url}: not a CellProfiler object table with the columns {needed} once each (missing: "
                         f"{missing}); its header is {_listed(header, 12)}")
    if ids == "track":
        needed += _parent_columns(header, url)
    if "Location_Center_Z" in header:
        needed.append("Location_Center_Z")
    short = next((n for n, line in enumerate(body, 2) if len(line) != len(header)), None)
    if short is not None:
        raise ValueError(f"{url}: line {short} has {len(body[short - 2])} cells and the header {len(header)}")
    if not body:
        raise ValueError(f"{url}: the table has no rows")
    column = {name: [line[header.index(name)] for line in body] for name in needed}
    image = _whole(column["ImageNumber"], "ImageNumber", url)
    number = _whole(column["ObjectNumber"], "ObjectNumber", url)
    x = _real(column["Location_Center_X"], "Location_Center_X", url)
    y = _real(column["Location_Center_Y"], "Location_Center_Y", url)
    if "Location_Center_Z" in column and _real(column["Location_Center_Z"], "Location_Center_Z", url).any():
        raise ValueError(f"{url}: Location_Center_Z is not 0 on every row; this snippet marks the cells of a 2D series")
    if number.min() < 1:
        raise ValueError(f"{url}: ObjectNumber {number.min()}: CellProfiler numbers the objects of an image from 1")
    order = np.lexsort((number, image))
    image, number, x, y = image[order], number[order], x[order], y[order]
    same = np.flatnonzero((np.diff(image) == 0) & (np.diff(number) == 0))
    if len(same):
        i = int(same[0])
        raise ValueError(f"{url}: {len(same)} rows repeat an (ImageNumber, ObjectNumber), the first {image[i]}, "
                         f"{number[i]}: a cell of a frame has one row")
    images = np.unique(image)
    if images[0] != 1 or images[-1] != frames or len(images) != frames:
        without = sorted(set(range(1, frames + 1)) - set(images.tolist()))
        raise ValueError(
            f"{url}: the table's ImageNumber runs {images[0]}..{images[-1]} ({len(images)} images with cells) and "
            f"the urls name {frames} frames"
            + (f"; frames without a row: {_listed([str(n) for n in without], 12)}" if without else "")
            + ". ImageNumber k is the k-th frame of the series it was made on: bind all frames of that series (the "
            f"raw's urls, and `frames: {images[-1]}` where they are counted up), and a table with its own series")
    cols = np.floor(x + 0.5).astype(np.int64)
    rows = np.floor(y + 0.5).astype(np.int64)
    outside = (rows < 0) | (rows >= height) | (cols < 0) | (cols >= width)
    if outside.any():
        raise ValueError(f"{url}: {int(outside.sum())} of {len(rows)} centres lie off the frames ({height} rows x "
                         f"{width} columns): Location_Center_X spans {x.min():.2f}..{x.max():.2f} and "
                         f"Location_Center_Y {y.min():.2f}..{y.max():.2f}. The table was made on other images")
    if ids == "track":
        a, b = needed[4], needed[5]
        values = _track_ids(image, number, _whole(column[a], a, url)[order], _whole(column[b], b, url)[order], url)
    else:
        values = number
    starts = np.searchsorted(image, np.arange(1, frames + 2))
    return _Table(starts, rows, cols, values)


class _Points:
    """The label: frame t holds the cells whose ImageNumber is t + 1, one pixel each."""
    axes = "tyx"
    dtype = np.dtype(np.uint32)
    access = "chunk"        # a read marks the table's rows of one frame and fetches nothing
    voxel_size_nm: dict[str, float] | None = None

    def __init__(self, table: _Table, shape: tuple[int, int, int], voxel_size_nm: dict[str, float] | None):
        self._table = table
        self.shape = shape
        self.voxel_size_nm = voxel_size_nm
        if table.ids.max() > np.iinfo(self.dtype).max:
            raise ValueError(f"the largest id, {table.ids.max()}, does not fit uint32")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        asked = _asked(region, self.axes, self.shape)
        ts, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(ts), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            table = self._table
            for i, t in enumerate(ts.tolist()):
                a, b = int(table.starts[t]), int(table.starts[t + 1])
                r, c, v = table.rows[a:b], table.cols[a:b], table.ids[a:b]
                keep = (r >= y0) & (r < y1) & (c >= x0) & (c < x1)
                r, c, v = r[keep], c[keep], v[keep]
                by_id = np.argsort(-v, kind="stable")       # of two cells on one pixel the lower id stays
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                box[r[by_id] - y0, c[by_id] - x0] = v[by_id]
                out[i] = box[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


# ---------------------------------------------------------------------------------------------------------------


def open_array(src: Source, io: IO) -> Array:
    ids = src.params.get("ids")
    frames = src.params.get("frames")
    files: list[str] = []
    tables: list[str] = []
    for url in src.urls:
        for one in io.expand(url):
            (tables if _is_table(one) else files).append(one)
    if len(tables) > 1:
        raise ValueError(f"the urls name {len(tables)} .csv tables ({_listed([_name(u) for u in tables])}); a label "
                         "is one table and the frames of its series")
    if ids is not None and (not tables or ids not in IDS):
        raise ValueError(f"ids: {ids!r}: `ids` says what a label's points hold, one of {list(IDS)} (default track), "
                         "and is set only where the urls name the .csv table")
    series = _Frames(io, _ordered(list(dict.fromkeys(files)), frames), counted=frames is not None)
    if not tables:
        return series
    t, height, width = series.shape
    return _Points(_table(io, tables[0], ids or "track", t, height, width), series.shape, series.voxel_size_nm)
