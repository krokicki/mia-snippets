"""A label only: the particles that a single-particle track table places on one frame of its TIFF movie, marked on
that frame's grid as `yx` instance points whose ids are the TrackIDs.

The table is comma-separated text whose first line names its columns, one particle at one time per line after it:

    x,y,TrackID,frame
    2.1452,1.2164,1000000081,0.3040001392364502

(`<cell>_gem_Position_Filtered.csv` of figshare 33860761, GEM nanoparticle tracks in U2OS cells; each pairs with the
movie `<cell>_gem.tif`, an ImageJ hyperstack, tifffile axes TYX (400, 512, 512) uint8.) Read by name are `x`, `y`,
`TrackID` and `frame`; any other column is not read.

`urls` are the table and the movie, in either order, told apart by their first bytes (the links of figshare carry no
file name). Of the movie only the header is read (its frames, rows and columns, its voxel size), never a pixel.

Neither `x`, `y` nor `frame` is an index, and no file says what they are:

- `x` and `y` are lengths from the frame's top left corner, in a unit the files do not state. `params.pixel_size`
  is the size of one movie pixel in that unit: a row marks the pixel its position lies in, column
  floor(x / pixel_size), row floor(y / pixel_size). The tested tables are in 0.4 of the unit of their movies'
  header (0.1465 micron per pixel): pixel_size 0.0586, measured on the pixels (README).
- `frame` is a time. The table's distinct times, in order, are the movie's frames: the step from one to the next
  is a whole number of frame intervals, mostly one, and more where no particle has a row on the frames between.
  When the times span as many frames as the movie has, the first is frame 0; when they span fewer, the files do
  not say which frame the first one is, and `params.first_frame` does.

An Array has no time axis, so `params.t` fixes the frame, as it does for the raw. Every row of the table is checked
at open; the marks of frame `t` are kept, and a read paints them."""
from __future__ import annotations

import csv
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
COLUMNS = ("x", "y", "TrackID", "frame")
TABLE_MAX = 64 << 20     # bytes of the largest table read (the largest of the tested dataset is 6.3 MB)
ID_MAX = 4294967295      # a TrackID is the label's value as it is, and the label is uint32
CLOCK = 0.3              # how far the step between two of the table's times may lie from a whole number of intervals
INTERVAL = 0.05          # how far the table's interval may lie from the one the movie's header gives, as a fraction
TESTED = 0.4             # the unit of the tested tables, as a fraction of the unit of their movies' header
SHOWN = 12               # runs of frames that an error lists at most
READS = ("this snippet reads a track table (comma-separated text whose first line names the columns, among them "
         "x, y, TrackID and frame; one particle at one time per line) and the TIFF movie it was made on")


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _runs(values: np.ndarray) -> str:
    """Sorted whole numbers as runs, '11..603' or '3, 7..9, ...', at most SHOWN of them."""
    runs: list[list[int]] = []
    for v in sorted(set(int(v) for v in values)):
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    text = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    return ", ".join(text) + (f", ... ({len(runs) - SHOWN} more runs)" if len(runs) > SHOWN else "")


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _whole(params: dict, name: str) -> int | None:
    value = params.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        raise ValueError(f"params.{name} must be an integer, got {value!r}")
    return value


class _Movie:
    """What the movie's header says: its frames, the rows and columns of a frame, the voxel size and the frame
    interval. tifffile's first series without its axes of length 1 must be TYX (one page per frame) or YX."""

    def __init__(self, fh: BinaryIO, url: str):
        with tifffile.TiffFile(fh) as tif:
            series = tif.series[0] if tif.series else None
            kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"] if series else []
            axes = "".join(a for a, _ in kept)
            if axes not in ("TYX", "YX"):
                offered = [f"{s.axes!r} {tuple(s.shape)}" for s in tif.series]
                raise ValueError(f"{url}: the movie must be the frames of one grey channel, tifffile axes TYX (one "
                                 "page per frame, as tiff-zip-member-timepoint reads it for the raw) or one YX page: "
                                 f"the table gives each row a time, an x and a y; the file has {len(tif.series)} "
                                 f"series: {offered}")
            self.frames = kept[0][1] if axes == "TYX" else 1
            self.shape = (kept[-2][1], kept[-1][1])
            self.voxel_size_nm = _voxel_size(tif)
            interval = (tif.imagej_metadata or {}).get("finterval") if tif.is_imagej else None
            self.interval = float(interval) if isinstance(interval, (int, float)) and interval > 0 else None


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """What the movie's header says: OME PhysicalSizeY/X, or ImageJ's unit with X/YResolution; None when it says
    nothing. The same rule as tiff-zip-member-timepoint, so the label reports what the raw reports."""
    out: dict[str, float] = {}
    if tif.is_ome:
        image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        pixels = (image[0] if isinstance(image, list) else image)["Pixels"]
        for a in "yx":
            size, unit = pixels.get(f"PhysicalSize{a.upper()}"), pixels.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if size and unit in NM:
                out[a] = float(size) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
    return out or None


class _Table:
    """Every row of one track table: its x, y, TrackID and time, in the file's order."""

    def __init__(self, fh: BinaryIO, url: str):
        data = fh.read(TABLE_MAX + 1)
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: the table is larger than {TABLE_MAX} bytes")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ValueError(f"{url}: the file is neither a TIFF nor UTF-8 text ({e}); {READS}") from None
        reader = csv.reader(text.splitlines())
        at: list[int] | None = None
        width = 0
        x: list[float] = []
        y: list[float] = []
        ids: list[int] = []
        times: list[float] = []
        for cells in reader:
            cells = [c.strip() for c in cells]
            if not any(cells):
                continue
            if at is None:
                if not all(cells.count(c) == 1 for c in COLUMNS):
                    raise ValueError(f"{url}: the first line names the columns {[c[:40] for c in cells[:40]]}, not "
                                     f"{', '.join(COLUMNS)} once each, separated by commas; {READS}")
                at, width = [cells.index(c) for c in COLUMNS], len(cells)
                continue
            if len(cells) != width:
                raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {width}")
            px, py, pid, time = (_finite(cells[i]) for i in at)
            if px is None or py is None or time is None:
                raise ValueError(f"{url}: line {reader.line_num}: x, y and frame must be finite numbers, got "
                                 f"{[cells[i][:40] for i in (at[0], at[1], at[3])]}")
            if pid is None or pid != math.floor(pid) or not 1 <= pid <= ID_MAX:
                raise ValueError(f"{url}: line {reader.line_num}: TrackID must be a whole number from 1 to {ID_MAX} "
                                 f"(it is the label's value as it is, uint32, and 0 is the background), got "
                                 f"{cells[at[2]][:40]!r}")
            x.append(px)
            y.append(py)
            ids.append(int(pid))
            times.append(time)
        if at is None or not ids:
            raise ValueError(f"{url}: the table has {'a header line and no rows' if at else 'no lines'}; {READS}")
        self.x, self.y = np.array(x), np.array(y)
        self.ids, self.times = np.array(ids, np.int64), np.array(times)


def _frames(table: _Table, movie: _Movie, first: int | None, url: str) -> np.ndarray:
    """The 0-based frame of every row. The table's distinct times in order are frames; the step between two of
    them is a whole number of frame intervals, the interval being the mean of the steps of one frame (those up to
    1.5 times the smallest step)."""
    distinct, rank = np.unique(table.times, return_inverse=True)
    index = np.zeros(len(distinct), np.int64)
    if len(distinct) > 1:
        steps = np.diff(distinct)
        interval = float(steps[steps <= 1.5 * steps.min()].mean())      # the smallest steps are of one frame
        whole = np.floor(steps / interval + 0.5)
        clock = (f"{url}: the column 'frame' is read as times, a whole number of frame intervals apart: the table "
                 f"has {len(distinct)} distinct values from {distinct[0]:.6g} to {distinct[-1]:.6g}, and the steps "
                 f"of one frame between them average {interval:.6g}")
        off = np.abs(steps / interval - whole)
        if off.max() > CLOCK:
            worst = int(off.argmax())
            raise ValueError(f"{clock}, but the step from {distinct[worst]:.6g} to {distinct[worst + 1]:.6g} is "
                             f"{steps[worst] / interval:.2f} of them. These are not the times of the frames of one "
                             "movie")
        if movie.interval and abs(interval / movie.interval - 1) > INTERVAL:
            raise ValueError(f"{clock}, where the movie's header gives a frame interval of {movie.interval:.6g} "
                             "(ImageJ finterval). The times are in another unit, or the table has too few rows to "
                             "show the interval, or it is of another movie")
        index[1:] = np.cumsum(whole)
    span = int(index[-1]) + 1
    spans = (f"{url}: the table's {len(distinct)} distinct times ({distinct[0]:.6g} to {distinct[-1]:.6g}) span "
             f"{span} frame(s) and the movie has {movie.frames}")
    if span > movie.frames:
        raise ValueError(f"{spans}: the table is not of this movie")
    if first is None and span < movie.frames:
        raise ValueError(f"{spans}, so the files do not say which frame the first time is: set params.first_frame, "
                         f"its 0-based frame, one of 0..{movie.frames - span} (to be measured on the pixels: the "
                         "marks of a frame lie on bright spots of that frame and not of its neighbours), with a "
                         "reason in the binding")
    if first is not None and not 0 <= first <= movie.frames - span:
        raise ValueError(f"{spans}, so params.first_frame, the 0-based frame of the first time, is "
                         + (f"one of 0..{movie.frames - span}" if span < movie.frames else "0 (or left out)")
                         + f", got {first}")
    return (first or 0) + index[rank]


def _pixel_size(value: object, table: _Table, movie: _Movie, url: str) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    h, w = movie.shape

    def span(size: float) -> str:
        return (f"columns {math.floor(table.x.min() / size)}..{math.floor(table.x.max() / size)} and rows "
                f"{math.floor(table.y.min() / size)}..{math.floor(table.y.max() / size)}")

    said = ""
    vs = movie.voxel_size_nm or {}
    if vs.get("x") and vs.get("x") == vs.get("y"):
        micron = vs["x"] / 1e3
        said = (f" The movie's header gives {micron:.6g} micron per pixel. Were the table in micron (pixel_size "
                f"{micron:.6g}), its positions would span {span(micron)}; the tables this snippet was written for "
                f"(figshare 33860761) are in {TESTED} of their header's unit, measured on the pixels (pixel_size "
                f"{TESTED * micron:.6g}: {span(TESTED * micron)}).")
    raise ValueError(f"{url}: params.pixel_size must be a number above 0, got {value!r}: the size of one movie pixel "
                     "in the unit of the table's x and y, which neither file states. A row marks column "
                     f"floor(x / pixel_size), row floor(y / pixel_size). The table's x spans {table.x.min():.6g}.."
                     f"{table.x.max():.6g} and its y {table.y.min():.6g}..{table.y.max():.6g}; a frame is {h} rows "
                     f"by {w} columns.{said} Set it with a reason in the binding")


class _Points:
    """The particles of one frame, each on its one pixel, on the frame's grid."""
    axes = "yx"
    access = "plane"     # a read costs no bytes: the frame's marks are held, and a plane is painted from them

    def __init__(self, shape: tuple[int, int], voxel_size_nm: dict[str, float] | None,
                 rows: np.ndarray, cols: np.ndarray, ids: np.ndarray):
        self.shape, self.voxel_size_nm, self.dtype = shape, voxel_size_nm, np.dtype(np.uint32)
        self._rows, self._cols, self._ids = rows, cols, ids     # no pixel twice

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - {"y", "x"}:
            raise ValueError(f"region {sorted(region)} names axes the array (yx) does not have")
        plane = np.zeros(self.shape, self.dtype)
        plane[self._rows, self._cols] = self._ids
        return np.array(plane[region.get("y", slice(None)), region.get("x", slice(None))])


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    t, first = _whole(params, "t"), _whole(params, "first_frame")
    if len(src.urls) != 2:
        raise ValueError(f"urls must be one track table and the movie it was made on, got {len(src.urls)}: "
                         f"{list(src.urls)}; {READS}")
    movies: list[_Movie] = []
    tables: list[tuple[_Table, str]] = []
    for url in src.urls:
        fh = _file(io, url)
        try:
            is_tiff = fh.read(4) in TIFF
            fh.seek(0)
            if is_tiff:
                movies.append(_Movie(fh, url))
            else:
                tables.append((_Table(fh, url), url))
        finally:
            fh.close()
    if len(movies) != 1:
        raise ValueError(f"urls must be one track table and the movie it was made on; of {list(src.urls)}, "
                         f"{len(movies)} start as a TIFF and {len(tables)} are tables; {READS}")
    movie, (table, url) = movies[0], tables[0]
    h, w = movie.shape

    size = _pixel_size(params.get("pixel_size"), table, movie, url)
    cols, rows = np.floor(table.x / size), np.floor(table.y / size)
    outside = (cols < 0) | (cols >= w) | (rows < 0) | (rows >= h)
    if outside.any():
        raise ValueError(f"{url}: {int(outside.sum())} of the {len(cols)} rows lie outside the frame, {h} rows by {w} "
                         f"columns: with params.pixel_size {size:g} the table's positions span columns "
                         f"{int(cols.min())}..{int(cols.max())} and rows {int(rows.min())}..{int(rows.max())} (x "
                         f"{table.x.min():.6g}..{table.x.max():.6g}, y {table.y.min():.6g}..{table.y.max():.6g}). "
                         "Positions are not shifted or clipped: the pixel size is another, or the table is of "
                         "another movie")

    frames = _frames(table, movie, first, url)
    keys, counts = np.unique(table.ids * movie.frames + frames, return_counts=True)
    if counts.max() > 1:
        twice = int(keys[counts.argmax()])
        raise ValueError(f"{url}: TrackID {twice // movie.frames} has {int(counts.max())} rows at one time (frame "
                         f"{twice % movie.frames}); a track is at one place on a frame")

    if t is None and movie.frames > 1:
        raise ValueError(f"the movie has {movie.frames} frames and an Array has no time axis: set params.t, the "
                         f"0-based frame of the raw this label pairs with (0..{movie.frames - 1}). The table has "
                         f"rows on the frames {_runs(frames)}")
    t = t or 0
    if not 0 <= t < movie.frames:
        raise ValueError(f"params.t {t} is not a frame of the movie, which has {movie.frames} (0..{movie.frames - 1})")
    here = np.flatnonzero(frames == t)
    if not len(here):
        raise ValueError(f"{url}: no track has a row on frame {t} (params.t). The table's {len(frames)} rows of "
                         f"{len(np.unique(table.ids))} tracks are on the frames {_runs(frames)} of "
                         f"0..{movie.frames - 1}")
    # of two particles on one pixel the lower TrackID stays
    here = here[np.argsort(table.ids[here], kind="stable")]
    r, c = rows[here].astype(np.int64), cols[here].astype(np.int64)
    _, kept = np.unique(r * w + c, return_index=True)
    return _Points((h, w), movie.voxel_size_nm, r[kept], c[kept], table.ids[here][kept].astype(np.uint32))
