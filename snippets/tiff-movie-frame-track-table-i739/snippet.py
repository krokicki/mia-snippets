"""One frame of a single-channel TIFF movie, or the tracks of a TrackMate track table marked on that frame.

Written for ExoFILT's test data (Zenodo 18962705): Micro-Manager OME-TIFF movies, tifffile axes TYX
(615, 700, 1023) uint16, each a deflated member of a zip, and two track tables shared by four movies each
(Annotations_FD1.csv, Annotations_FD2.csv: one row per TrackMate track).

An Array has no time axis, so a movie is presented one frame at a time: `params.t` fixes the frame and the array
is `yx`. Each frame of these movies holds the two channels of an image splitter side by side; `params.half`
presents one of them alone.

Urls decide the form:

- one movie (.tif): the raw, the frame's pixels as stored;
- one table (.csv) and one movie: a label on the frame's grid. A row is of the movie whose file name starts with
  `<EXPERIMENT>_<FILE_ID>_`. Each track alive at `t` (TRACK_START <= t <= TRACK_STOP, 0-based frames) marks the
  one pixel at row round(TRACK_Y_LOCATION), column round(TRACK_X_LOCATION), with the id of its class
  (`class_column` and `classes`) or with its TRACK_ID.

Of the movie the label form reads only the header."""
from __future__ import annotations

import csv
import math
import operator

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
HALVES = ("left", "right")
COLUMNS = ("EXPERIMENT", "FILE_ID", "TRACK_ID", "TRACK_START", "TRACK_STOP", "TRACK_X_LOCATION", "TRACK_Y_LOCATION")
TABLE_MAX = 64 << 20     # bytes of the largest table read (the tested ones are 0.5 MB)
SHOWN = 12               # entries of a list that an error spells out


def _file_name(url: str) -> str:
    """The file's name: of the member for `<zip>::<member>`, else of the url's path (no query)."""
    path = url.split("::", 1)[1] if "::" in url else url.split("#", 1)[0].split("?", 1)[0]
    return path.rstrip("/").rsplit("/", 1)[-1]


def _runs(values: list[int]) -> str:
    """Sorted whole numbers as runs, '11..603' or '3, 7..9, ...', at most SHOWN of them."""
    runs: list[list[int]] = []
    for v in sorted(set(values)):
        if runs and v == runs[-1][1] + 1:
            runs[-1][1] = v
        else:
            runs.append([v, v])
    text = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:SHOWN]]
    return ", ".join(text) + (f", ... ({len(runs) - SHOWN} more runs)" if len(runs) > SHOWN else "")


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _rows_of(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The rows lo..hi-1 that `key` needs of an axis of n, and `key` as an index into those rows."""
    if isinstance(key, slice):
        idx = range(n)[key]
        if not len(idx):
            return 0, 0, slice(0, 0)
        lo, stop = min(idx[0], idx[-1]), idx.stop - min(idx[0], idx[-1])
        return lo, max(idx[0], idx[-1]) + 1, slice(idx.start - lo, stop if stop >= 0 else None, idx.step)
    i = operator.index(key)
    i += n if i < 0 else 0
    if not 0 <= i < n:
        raise IndexError(f"index {key} out of range for an axis of {n}")
    return i, i + 1, 0


def _yx(region: dict[str, int | slice]) -> tuple[int | slice, int | slice]:
    if set(region) - {"y", "x"}:
        raise ValueError(f"region {sorted(region)} names axes the array (yx) does not have")
    return region.get("y", slice(None)), region.get("x", slice(None))


class _Movie:
    """Frame `t` of the first series of a TIFF movie (tifffile axes TYX, or one YX page), as yx."""
    axes = "yx"

    def __init__(self, url: str, io: IO, t: int | None, half: str | None):
        self.url = url
        try:
            self.tif, self.access = tifffile.TiffFile(io.open(url)), "plane"
        except NeedsFetch:      # a deflated member, or a server without Range: the whole file is staged
            self.tif, self.access = tifffile.TiffFile(io.fetch(url)), "file"
        tif = self.tif
        s = tif.series[0] if tif.series else None
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"] if s else []
        axes = "".join(s.axes[i] for i in keep) if s else ""
        if axes not in ("TYX", "YX") or s.keyframe.ndim != 2:
            offered = [f"{x.axes!r} {tuple(x.shape)} in {len(x.pages)} page(s)" for x in tif.series]
            raise ValueError(f"{url}: series 0 of the TIFF must be a single-channel movie, tifffile axes TYX (one "
                             f"page per frame) or one YX page; the file has {len(tif.series)} series: {offered}")
        self._series = s
        self.frames = s.shape[keep[0]] if axes == "TYX" else 1
        self.height, self.width = int(s.shape[-2]), int(s.shape[-1])
        self._stored = np.dtype(s.dtype).newbyteorder(tif.byteorder)
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        if self.dtype.kind not in "uif":
            raise ValueError(f"{url}: pages of type {self.dtype} are not read")
        if t is None and self.frames > 1:
            raise ValueError(f"{url}: the movie has {self.frames} frames and an Array has no time axis; set params.t, "
                             f"the 0-based frame to present (0..{self.frames - 1}, with a reason in the binding)")
        self.t = t or 0
        if not 0 <= self.t < self.frames:
            raise ValueError(f"{url}: params.t {t} is not a frame of the movie, which has {self.frames} "
                             f"(0..{self.frames - 1})")
        if half is not None and self.width < 2:
            raise ValueError(f"{url}: params.half is set, but the frame is {self.width} wide")
        w = self.width // 2 if half else self.width
        self._x0 = self.width - w if half == "right" else 0
        self.shape = (self.height, w)
        self.voxel_size_nm = _voxel_size(tif)

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def _rows(self, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of the frame, full width, as stored."""
        page = self._series.pages[self.t]
        if page is None:
            raise ValueError(f"{self.url}: frame {self.t} has no page in the file")
        size = self.height * self.width * self._stored.itemsize
        if page.is_contiguous and page.keyframe.is_final and sum(page.databytecounts) == size:
            # uncompressed strips in one run: only the rows asked for are read
            fh, n = self.tif.filehandle, (hi - lo) * self.width * self._stored.itemsize
            fh.seek(page.dataoffsets[0] + lo * self.width * self._stored.itemsize)
            data = fh.read(n)
            if len(data) != n:
                raise ValueError(f"{self.url}: frame {self.t} ends after {len(data)} of the {n} bytes of rows "
                                 f"{lo}..{hi - 1}")
            return np.frombuffer(data, self._stored).reshape(hi - lo, self.width)
        return np.asarray(page.asarray())[lo:hi]      # compressed or tiled: the page is decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = _yx(region)
        lo, hi, rows = _rows_of(y, self.height)
        block = self._rows(lo, hi) if hi > lo else np.zeros((0, self.width), self._stored)
        half = block[:, self._x0:self._x0 + self.shape[1]]
        return np.array(half[rows, x], dtype=self.dtype)      # a copy, in the native byte order


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """y and x from OME PhysicalSizeY/X, else from ImageJ's unit and X/YResolution; None when the file says neither."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        image = tifffile.xml2dict(tif.ome_metadata).get("OME", {}).get("Image", {})
        pixels = (image[0] if isinstance(image, list) else image).get("Pixels", {})
        for a in "yx":
            v, unit = pixels.get(f"PhysicalSize{a.upper()}"), pixels.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if isinstance(v, (int, float)) and v > 0 and unit in NM:
                out[a] = float(v) * NM[unit]
    if not out and tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out or None


def _table(url: str, io: IO) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The table's column names and its rows as (line number, cells)."""
    try:
        data = io.open(url).read(TABLE_MAX + 1)
    except NeedsFetch:      # a deflated member, or a server without Range
        path = io.fetch(url)
        data = path.read_bytes() if path.stat().st_size <= TABLE_MAX else b" " * (TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: the table is larger than {TABLE_MAX} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: the table is not UTF-8 text ({e})") from None
    reader = csv.reader(text.splitlines())
    header: list[str] | None = None
    rows: list[tuple[int, list[str]]] = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if header is None:
            header = cells
            if len(set(header)) != len(header):
                raise ValueError(f"{url}: the header names a column twice: {header}")
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        rows.append((reader.line_num, cells))
    if header is None:
        raise ValueError(f"{url}: the table is empty")
    return header, rows


def _whole(text: str) -> int | None:
    """A whole number written as 41 or 41.0, else None."""
    try:
        v = float(text)
    except ValueError:
        return None
    return int(v) if math.isfinite(v) and v == math.floor(v) else None


def _number(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


class _Tracks:
    """The tracks alive at one frame, each at its one pixel, on the frame's grid."""
    axes = "yx"
    access = "plane"     # a read costs no bytes: the table is held, and a plane is painted from it

    def __init__(self, shape: tuple[int, int], dtype: np.dtype, voxel_size_nm: dict[str, float] | None,
                 marks: list[tuple[int, int, int]]):
        self.shape, self.dtype, self.voxel_size_nm = shape, dtype, voxel_size_nm
        self._marks = marks     # (row, column, value), painted in order: the last on a pixel stays

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = _yx(region)
        plane = np.zeros(self.shape, self.dtype)
        for row, col, value in self._marks:
            plane[row, col] = value
        return np.array(plane[y, x])


def _tracks(table_url: str, movie: _Movie, io: IO, params: dict) -> _Tracks:
    header, rows = _table(table_url, io)
    column, classes = params.get("class_column"), params.get("classes")
    missing = [c for c in COLUMNS if c not in header]
    if missing:
        raise ValueError(f"{table_url}: not a track table this snippet reads: it has no column {missing}; its "
                         f"columns are {header}")
    if (column is None) != (classes is None):
        raise ValueError("params.class_column and params.classes go together: the column that holds a track's "
                         "class and its values in the order of their ids; without both a track is marked with its "
                         f"TRACK_ID. The table's columns are {header}")
    if column is not None:
        if not isinstance(column, str) or column not in header:
            raise ValueError(f"{table_url}: params.class_column {column!r} is not a column of the table; its "
                             f"columns are {header}")
        if (not isinstance(classes, list) or not classes or len(classes) > 255 or len(set(map(str, classes))) != len(classes)
                or not all(isinstance(c, str) and c for c in classes)):
            raise ValueError(f"params.classes must be 1 to 255 distinct values of the column {column!r} as text, in "
                             f"the order of their ids, got {classes!r}")
    at = {c: header.index(c) for c in COLUMNS + ((column,) if column else ())}

    # the rows of this movie: its file name starts with <EXPERIMENT>_<FILE_ID>_
    name = _file_name(movie.url)
    counts: dict[str, int] = {}
    for _, cells in rows:
        prefix = f"{cells[at['EXPERIMENT']]}_{cells[at['FILE_ID']]}_"
        counts[prefix] = counts.get(prefix, 0) + 1
    mine = [p for p in counts if name.startswith(p)]
    if len(mine) != 1:
        offered = _some([f"{p}* ({n} rows)" for p, n in sorted(counts.items())])
        raise ValueError(f"{table_url}: {'no row is' if not mine else 'rows of several movies are'} of the movie "
                         f"{name!r}. A row is of the movie whose file name starts with <EXPERIMENT>_<FILE_ID>_; the "
                         f"table has rows for the movies {offered}")
    kept = [(line, cells) for line, cells in rows
            if f"{cells[at['EXPERIMENT']]}_{cells[at['FILE_ID']]}_" == mine[0]]

    # every row of the movie is checked, whatever its frames: the table has to fit the movie as a whole
    tracks: list[tuple[int, int, int, int, int, str]] = []     # start, stop, row, column, TRACK_ID, class
    bad_frames: list[str] = []
    for line, cells in kept:
        tid, start, stop = (_whole(cells[at[c]]) for c in ("TRACK_ID", "TRACK_START", "TRACK_STOP"))
        x, y = _number(cells[at["TRACK_X_LOCATION"]]), _number(cells[at["TRACK_Y_LOCATION"]])
        if tid is None or tid < 0 or x is None or y is None:
            raise ValueError(f"{table_url}: line {line}: TRACK_ID must be a whole number from 0 and "
                             f"TRACK_X_LOCATION, TRACK_Y_LOCATION finite numbers, got "
                             f"{[cells[at[c]] for c in ('TRACK_ID', 'TRACK_X_LOCATION', 'TRACK_Y_LOCATION')]}")
        if start is None or stop is None or not 0 <= start <= stop < movie.frames:
            bad_frames.append(f"line {line}: {cells[at['TRACK_START']]}..{cells[at['TRACK_STOP']]}")
            continue
        tracks.append((start, stop, math.floor(y + 0.5), math.floor(x + 0.5), tid,
                       cells[at[column]] if column else ""))
    if bad_frames:
        raise ValueError(f"{table_url}: TRACK_START and TRACK_STOP are read as 0-based frames of the movie "
                         f"(whole numbers, 0 <= start <= stop <= {movie.frames - 1}), and {len(bad_frames)} of the "
                         f"{len(kept)} rows of {name!r} are not ({_some(bad_frames)}). A table in seconds or of "
                         "another movie is not read")
    h, w = movie.shape
    outside = [(t[2], t[3]) for t in tracks if not (0 <= t[2] < h and 0 <= t[3] < w)]
    if outside:
        xs, ys = [t[3] for t in tracks], [t[2] for t in tracks]
        raise ValueError(f"{table_url}: {len(outside)} of the {len(tracks)} tracks of {name!r} lie outside the array, "
                         f"{h} rows by {w} columns ({'the ' + params['half'] + ' half of ' if params.get('half') else ''}"
                         f"a frame {movie.height} by {movie.width}): the table's rows span {min(ys)}..{max(ys)} and "
                         f"its columns {min(xs)}..{max(xs)}. Positions are read as pixels of the array, x along the "
                         "columns; they are not shifted or scaled")
    if column:
        found: dict[str, int] = {}
        for t in tracks:
            found[t[5]] = found.get(t[5], 0) + 1
        if set(found) - set(classes):
            raise ValueError(f"{table_url}: params.classes {classes} does not list every value of the column "
                             f"{column!r}; for {name!r} it holds {_some([f'{v!r} ({n} tracks)' for v, n in sorted(found.items())])}")

    # the frame
    alive = [t for t in tracks if t[0] <= movie.t <= t[1]]
    if not alive:
        frames = sorted({f for t in tracks for f in range(t[0], t[1] + 1)})
        by_class = ""
        if column:
            by_class = "; " + "; ".join(
                f"{c!r} at {_runs([f for t in tracks if t[5] == c for f in range(t[0], t[1] + 1)]) or 'no frame'}"
                for c in classes)
        raise ValueError(f"{table_url}: no track of {name!r} is alive at frame {movie.t} (params.t). Its "
                         f"{len(tracks)} tracks cover the frames {_runs(frames) or '(none)'} of 0..{movie.frames - 1}"
                         f"{by_class}")
    if column:
        dtype = np.dtype(np.uint8)
        # painted from the last class to the first, so that of two tracks on one pixel the first listed class stays
        marks = sorted(((r, c, classes.index(k) + 1) for _, _, r, c, _, k in alive), key=lambda m: -m[2])
    else:
        ids = [t[4] for t in tracks]
        if min(ids) < 1:
            raise ValueError(f"{table_url}: a track of {name!r} has TRACK_ID 0, which is the background's value; set "
                             f"params.class_column and params.classes to mark classes instead (columns: {header})")
        dtype = np.dtype(np.uint16 if max(ids) <= 65535 else np.uint32)
        if max(ids) > 4294967295:
            raise ValueError(f"{table_url}: TRACK_ID {max(ids)} does not fit a 32-bit label")
        if len(set(ids)) != len(ids):
            raise ValueError(f"{table_url}: a TRACK_ID is on two rows of {name!r}; ids would not tell tracks apart")
        # painted from the highest id to the lowest, so that of two tracks on one pixel the lower id stays
        marks = sorted(((r, c, i) for _, _, r, c, i, _ in alive), key=lambda m: -m[2])
    return _Tracks(movie.shape, dtype, movie.voxel_size_nm, marks)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    t, half = params.get("t"), params.get("half")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be an integer, got {t!r}")
    if half is not None and half not in HALVES:
        raise ValueError(f"params.half must be one of {list(HALVES)} or left out (the whole frame), got {half!r}")
    tables = [u for u in src.urls if _file_name(u).lower().endswith(".csv")]
    movies = [u for u in src.urls if _file_name(u).lower().endswith((".tif", ".tiff"))]
    if len(movies) != 1 or len(tables) > 1 or len(tables) + len(movies) != len(src.urls):
        raise ValueError("urls must be one movie (.tif, the raw) or one track table (.csv) and one movie (a label), "
                         f"got {len(movies)} movie(s), {len(tables)} table(s) and "
                         f"{len(src.urls) - len(movies) - len(tables)} other(s): {list(src.urls)}")
    label_only = [k for k in ("class_column", "classes") if params.get(k) is not None]
    if not tables and label_only:
        raise ValueError(f"params {label_only} are for the label form (urls: a track table and the movie); the urls "
                         "name a movie alone")
    if tables and half == "right":
        raise ValueError("params.half 'right' has no label: a table's positions are pixels of the left half of the "
                         "frame (or of the whole frame, half left out)")
    movie = _Movie(movies[0], io, t, half)
    return _tracks(tables[0], movie, io, params) if tables else movie
