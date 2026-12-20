"""A single-channel TIFF movie whole, as one array with a t axis, or the spots of a TrackMate spots table marked
on its frames.

Written for the CellTracksColab filopodia dataset (Zenodo 11285514): 112 ImageJ movies, tifffile axes TYX
(180, 512, 512) or (180, 488, 488) uint16, each a deflated member of one of nine Raw_<construct>_R<n>.zip, and
for each a TrackMate spots table (`<movie stem>-spots.csv`, a member of Tracks.zip): one row per detected MYO10
punctum per frame, with the track it belongs to.

Urls decide the form:

- one movie (.tif, .tiff): the raw, `tyx`, frame t being page t of the file's series, the pixels as stored;
- one spots table (.csv) and its movie: a label of the same extent, `tyx`. Frame t holds the rows whose FRAME is
  t; a frame without a spot is an empty plane. POSITION_X and POSITION_Y are lengths (micron in the tested
  tables, as the table's units line says), so a spot's pixel is column floor(POSITION_X / pixel size + 0.5), row
  floor(POSITION_Y / pixel size + 0.5), the pixel size being the movie's own calibration. The pixel holds
  TRACK_ID + 1 (TRACK_ID starts at 0, the background's value); with `mark: disc` so does every pixel within the
  row's RADIUS of the position.

The table is named after the movie (`<movie stem>-spots.csv`; another name is refused), and where the table
gives its spots a time and the movie a frame interval the two must agree: movies of one name lie in several of
the zips, each with its own interval.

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
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "mm": 1e6}                      # ImageJ's escaped form
PIXEL = ("pixel", "pixels", "px")
SECONDS = ("s", "sec", "secs", "second", "seconds")
MARKS = ("point", "disc")
UNTRACKED = ("skip",)
OUTSIDE = ("skip",)
COLUMNS = ("TRACK_ID", "POSITION_X", "POSITION_Y", "FRAME")
HEADER_LINES = 4         # TrackMate writes four: column ids, names, short names, units
TABLE_MAX = 64 << 20     # bytes of the largest table read (the tested ones are 1.6 to 14 MB)
STEP_TOLERANCE = 1e-3    # a table's time step and a movie's frame interval agree within this part of the interval
SHOWN = 12               # entries of a list that an error spells out


def _file_name(url: str) -> str:
    """The file's name: of the member for `<zip>::<member>`, else of the url's path (no query). A repository's
    `.../files/<name>/content` is `<name>`."""
    if "::" in url:
        return url.split("::", 1)[1].rstrip("/").rsplit("/", 1)[-1]
    parts = url.split("#", 1)[0].split("?", 1)[0].rstrip("/").split("/")
    return parts[-2] if parts[-1] == "content" and len(parts) > 3 and "." in parts[-2] else parts[-1]


def _stem(name: str) -> str:
    """A movie's file name without .tif or .tiff, and without the .ome before it."""
    stem = name.rsplit(".", 1)[0]
    return stem[:-4] if stem.lower().endswith(".ome") else stem


def _runs(values: list[int]) -> str:
    """Sorted whole numbers as runs, '0..20' or '3, 7..9, ...', at most SHOWN of them."""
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


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The run lo..hi-1 that `key` needs of an axis of n, and `key` as an index into that run."""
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


def _tyx(region: dict[str, int | slice], frames: int) -> tuple[int, int | slice, int | slice]:
    """The frame a region names, and its rows and columns. A region names one frame (SPEC §2): t is an index."""
    if set(region) - {"t", "y", "x"}:
        raise ValueError(f"region {sorted(region)} names axes the array (tyx) does not have")
    t = region.get("t", 0 if frames == 1 else None)
    if t is None or isinstance(t, slice):
        raise ValueError(f"a read is of one frame: region['t'] must be an index in 0..{frames - 1}, got {t!r}")
    t = operator.index(t)
    t += frames if t < 0 else 0
    if not 0 <= t < frames:
        raise IndexError(f"frame {region['t']} out of range for a movie of {frames} frames")
    return t, region.get("y", slice(None)), region.get("x", slice(None))


class _Movie:
    """The first series of a TIFF movie (tifffile axes TYX, or one YX page: a movie of one frame), as tyx."""
    axes = "tyx"

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self.tif, staged = tifffile.TiffFile(io.open(url)), False
        except NeedsFetch:      # a deflated member, or a server without Range: the whole file is staged
            self.tif, staged = tifffile.TiffFile(io.fetch(url)), True
        tif = self.tif
        s = tif.series[0] if tif.series else None
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"] if s else []
        axes = "".join(s.axes[i] for i in keep) if s else ""
        if axes not in ("TYX", "YX") or s.keyframe.ndim != 2:
            offered = [f"{x.axes!r} {tuple(x.shape)} in {len(x.pages)} page(s)" for x in tif.series]
            raise ValueError(f"{url}: series 0 of the TIFF must be a single-channel movie, tifffile axes TYX (one "
                             f"page per frame) or one YX page; the file has {len(tif.series)} series: {offered}")
        self._series = s
        self.frames = int(s.shape[keep[0]]) if axes == "TYX" else 1
        self.height, self.width = int(s.shape[-2]), int(s.shape[-1])
        if len(s.pages) != self.frames:
            raise ValueError(f"{url}: the movie's {self.frames} frames are not one page each: the series has "
                             f"{len(s.pages)} pages")
        self.shape = (self.frames, self.height, self.width)
        self._stored = np.dtype(s.dtype).newbyteorder(tif.byteorder)
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        if self.dtype.kind not in "uif":
            raise ValueError(f"{url}: pages of type {self.dtype} are not read")
        # a staged file costs the file; by range, the rows under a box where the pages are uncompressed strips in
        # one run, and the page where it has to be decoded whole
        key = s.keyframe
        self.access = "file" if staged else "chunk" if key.is_contiguous and key.is_final else "plane"
        self.voxel_size_nm = _voxel_size(tif)
        self.interval_s = _interval(tif)
        self._pages: dict[int, tifffile.TiffPage | tifffile.TiffFrame] = {}
        self._decoded: tuple[int, np.ndarray] | None = None     # the last frame that was decoded whole

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        if hasattr(self, "tif"):
            self.tif.close()

    def _rows(self, t: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of frame t, full width, as stored. Frame t is page t of the series."""
        page = self._pages.get(t)
        if page is None:      # a frame's page directory is read once
            page = self._pages[t] = self._series.pages[t]
            if page is None:
                raise ValueError(f"{self.url}: frame {t} has no page in the file")
        size = self.height * self.width * self._stored.itemsize
        if page.is_contiguous and page.keyframe.is_final and sum(page.databytecounts) == size:
            # uncompressed strips in one run: only the rows asked for are read
            fh, n = self.tif.filehandle, (hi - lo) * self.width * self._stored.itemsize
            fh.seek(page.dataoffsets[0] + lo * self.width * self._stored.itemsize)
            data = fh.read(n)
            if len(data) != n:
                raise ValueError(f"{self.url}: frame {t} ends after {len(data)} of the {n} bytes of rows "
                                 f"{lo}..{hi - 1}")
            return np.frombuffer(data, self._stored).reshape(hi - lo, self.width)
        if self._decoded is None or self._decoded[0] != t:      # compressed or tiled: the page is decoded whole
            self._decoded = (t, np.asarray(page.asarray()).reshape(self.height, self.width))
        return self._decoded[1][lo:hi]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t, y, x = _tyx(region, self.frames)
        lo, hi, rows = _span(y, self.height)
        block = self._rows(t, lo, hi) if hi > lo else np.zeros((0, self.width), self._stored)
        return np.array(block[rows, x], dtype=self.dtype)      # a copy, in the native byte order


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
    return out if set(out) == {"y", "x"} else None


def _interval(tif: tifffile.TiffFile) -> float | None:
    """The seconds between two frames as ImageJ states them (finterval, in seconds unless tunit says otherwise);
    None when the file states none."""
    meta = tif.imagej_metadata or {} if tif.is_imagej else {}
    value, unit = meta.get("finterval"), str(meta.get("tunit", "sec")).lower()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or unit not in SECONDS:
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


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


def _table(url: str, io: IO) -> tuple[list[str], list[str] | None, list[tuple[int, list[str]]]]:
    """The table's column ids, the cells of its units line (None when it has none) and its rows as
    (line number, cells). The lines between the column ids and the first row whose FRAME is a whole number are
    header lines (TrackMate writes names, short names and units); the units line is the one that gives
    POSITION_X a unit in brackets."""
    try:
        data = io.open(url).read(TABLE_MAX + 1)
    except NeedsFetch:      # a deflated member, or a server without Range
        path = io.fetch(url)
        data = path.read_bytes() if path.stat().st_size <= TABLE_MAX else b" " * (TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: the table is larger than {TABLE_MAX} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:      # TrackMate on Windows writes the micro sign of '(µm)' in the platform's charset
        text = data.decode("latin-1")
    reader = csv.reader(text.splitlines())
    header: list[str] | None = None
    units: list[str] | None = None
    extra = 0      # header lines after the column ids
    rows: list[tuple[int, list[str]]] = []
    for cells in reader:
        cells = [c.strip() for c in cells]
        if not any(cells):
            continue
        if header is None:
            header = cells
            if len(set(header)) != len(header):
                raise ValueError(f"{url}: the header names a column twice: {header}")
            missing = [c for c in COLUMNS if c not in header]
            if missing:
                tracks = ("; with TRACK_START and TRACK_STOP it is TrackMate's table of one row per track "
                          "(<movie>-tracks.csv), which has no position per frame: bind the spots table "
                          "(<movie>-spots.csv)") if {"TRACK_START", "TRACK_STOP"} <= set(header) else ""
                raise ValueError(f"{url}: not a TrackMate spots table: it has no column {missing}; its columns are "
                                 f"{header}{tracks}")
            frame, x = header.index("FRAME"), header.index("POSITION_X")
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        if not rows and _whole(cells[frame]) is None:
            extra += 1
            if extra >= HEADER_LINES:
                raise ValueError(f"{url}: line {reader.line_num} is neither a header line (TrackMate writes "
                                 f"{HEADER_LINES}: column ids, names, short names, units) nor a spot: its FRAME is "
                                 f"{cells[frame]!r}")
            if cells[x].startswith("(") and cells[x].endswith(")"):
                units = cells
            continue
        rows.append((reader.line_num, cells))
    if header is None:
        raise ValueError(f"{url}: the table is empty")
    return header, units, rows


def _unit(units: list[str] | None, header: list[str], column: str) -> str | None:
    """The unit the units line gives a column, without its brackets; None without a units line or a unit."""
    cell = units[header.index(column)] if units else ""
    return cell[1:-1].strip() or None if cell.startswith("(") and cell.endswith(")") else None


def _pixel_size(table_url: str, movie: _Movie, params: dict, header: list[str], units: list[str] | None,
                columns: tuple[str, ...]) -> tuple[float, float]:
    """The length of a pixel along y and x in the unit of the table's positions."""
    found = {c: _unit(units, header, c) for c in columns}
    said = ", ".join(f"{c} in {u!r}" if u else f"{c} without a unit" for c, u in found.items())
    given = params.get("pixel_size")
    if given is not None:
        if isinstance(given, bool) or not isinstance(given, (int, float)) or not math.isfinite(given) or given <= 0:
            raise ValueError(f"params.pixel_size must be a positive number, the length of one pixel in the unit of "
                             f"the table's positions, got {given!r}; the table gives {said}, and the movie says "
                             f"its pixels are {movie.voxel_size_nm} nm")
        return float(given), float(given)
    unit = found[columns[0]]
    if len(set(found.values())) != 1:
        raise ValueError(f"{table_url}: the units line gives the columns different units ({said}); set "
                         "params.pixel_size, the length of one pixel in the unit of the positions, if they are one "
                         "unit all the same")
    if unit is not None and unit.lower() in PIXEL:
        return 1.0, 1.0
    if unit not in NM:
        raise ValueError(f"{table_url}: {'the table has no units line' if unit is None else f'the unit {unit!r} is not known'} "
                         f"({said}), so the positions cannot be turned into pixels; set params.pixel_size, the "
                         "length of one pixel in the unit of the positions (1 when they are pixels). The movie says "
                         f"its pixels are {movie.voxel_size_nm} nm")
    if movie.voxel_size_nm is None:
        raise ValueError(f"{table_url}: the positions are in {unit!r} and the movie {movie.url} states no pixel size "
                         "(no OME PhysicalSize and no ImageJ unit with X/YResolution); set params.pixel_size, the "
                         f"length of one pixel in {unit!r}")
    return movie.voxel_size_nm["y"] / NM[unit], movie.voxel_size_nm["x"] / NM[unit]


def _same_movie(table_url: str, movie: _Movie, header: list[str], units: list[str] | None,
                rows: list[tuple[int, list[str]]]) -> None:
    """Raise when the table times its spots by another frame interval than the movie's. POSITION_T is FRAME times
    the interval of the movie TrackMate tracked; a table whose POSITION_T equals FRAME was made without one and
    says nothing, and so does a movie that states no interval."""
    if "POSITION_T" not in header or movie.interval_s is None:
        return
    if (_unit(units, header, "POSITION_T") or "").lower() not in SECONDS:
        return
    at_frame, at_time = header.index("FRAME"), header.index("POSITION_T")
    last = max(((_whole(cells[at_frame]) or 0, _number(cells[at_time])) for _, cells in rows),
               key=lambda found: found[0], default=(0, None))
    if last[0] <= 0 or last[1] is None:
        return
    step = last[1] / last[0]
    if abs(step - 1.0) <= 1e-9 or abs(step - movie.interval_s) <= STEP_TOLERANCE * movie.interval_s:
        return
    raise ValueError(f"{table_url}: the table is of another movie than {movie.url}: its spots are {step:.6g} s a "
                     f"frame apart (POSITION_T {last[1]:.6g} s at FRAME {last[0]}) and the movie says "
                     f"{movie.interval_s:.6g} s a frame (ImageJ finterval). Movies of one name can lie in several "
                     "archives, each with the tables of its own folder: bind the table that was made from this "
                     "movie")


class _Spots:
    """The spots of a table on the frames of its movie, each at its pixel or as a disc of its radius."""
    axes = "tyx"
    access = "plane"     # a read costs no bytes: the table is held, and a region is painted from its frame's rows

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, voxel_size_nm: dict[str, float] | None,
                 spots: dict[int, list[tuple[int, float, float, float, float]]], disc: bool):
        self.shape, self.dtype, self.voxel_size_nm = shape, dtype, voxel_size_nm
        # per frame: (value, y, x, radius along y, radius along x) in pixels, by value
        self._spots = {frame: sorted(found) for frame, found in spots.items()}
        self._disc = disc

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t, y, x = _tyx(region, self.shape[0])
        y0, y1, rows = _span(y, self.shape[1])
        x0, x1, cols = _span(x, self.shape[2])
        spots = self._spots.get(t, [])      # a frame without a spot is an empty plane
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not self._disc:
            for value, py, px, _, _ in reversed(spots):     # the lower id is painted last and stays
                r, c = math.floor(py + 0.5), math.floor(px + 0.5)
                if y0 <= r < y1 and x0 <= c < x1:
                    out[r - y0, c - x0] = value
            return np.array(out[rows, cols])
        # discs: a pixel in reach of several spots takes the one whose position is nearest (in units of the
        # spot's radius, which is the plain distance when the pixels are square), the lower id of two as near
        best = np.full(out.shape, np.inf)
        for value, py, px, ry, rx in spots:
            a0, a1 = max(y0, math.ceil(py - ry)), min(y1, math.floor(py + ry) + 1)
            b0, b1 = max(x0, math.ceil(px - rx)), min(x1, math.floor(px + rx) + 1)
            r, c = math.floor(py + 0.5), math.floor(px + 0.5)       # the spot's own pixel is always marked
            a0, a1, b0, b1 = min(a0, max(y0, r)), max(a1, min(y1, r + 1)), min(b0, max(x0, c)), max(b1, min(x1, c + 1))
            if a0 >= a1 or b0 >= b1:
                continue
            dy = (np.arange(a0, a1, dtype=np.float64) - py)[:, None]
            dx = (np.arange(b0, b1, dtype=np.float64) - px)[None, :]
            d = np.hypot(dy, dx)
            inside = (dy / ry) ** 2 + (dx / rx) ** 2 <= 1.0
            if a0 <= r < a1 and b0 <= c < b1:
                inside[r - a0, c - b0] = True
            window = (slice(a0 - y0, a1 - y0), slice(b0 - x0, b1 - x0))
            take = inside & (d < best[window])
            best[window][take] = d[take]
            out[window][take] = value
        return np.array(out[rows, cols])


def _spots(table_url: str, movie: _Movie, io: IO, params: dict) -> _Spots:
    header, units, rows = _table(table_url, io)
    disc = params.get("mark", "point") == "disc"
    if disc and "RADIUS" not in header:
        raise ValueError(f"{table_url}: params.mark 'disc' needs the column RADIUS, which the table does not have; "
                         f"its columns are {header}")
    at = {c: header.index(c) for c in COLUMNS + (("RADIUS",) if disc else ())}
    sy, sx = _pixel_size(table_url, movie, params, header, units,
                         ("POSITION_X", "POSITION_Y") + (("RADIUS",) if disc else ()))
    name = _file_name(movie.url)
    if not rows:
        raise ValueError(f"{table_url}: the table has no spot (no row after its header lines)")

    # every row is checked, whatever its frame: the table has to fit the movie as a whole
    spots: list[tuple[int, int | None, float, float, float, float]] = []    # frame, TRACK_ID, y, x, radii (pixels)
    bad_frames: list[str] = []
    for line, cells in rows:
        frame, x, y = _whole(cells[at["FRAME"]]), _number(cells[at["POSITION_X"]]), _number(cells[at["POSITION_Y"]])
        tid = _whole(cells[at["TRACK_ID"]]) if cells[at["TRACK_ID"]] else None
        radius = _number(cells[at["RADIUS"]]) if disc else 0.0
        if x is None or y is None or (cells[at["TRACK_ID"]] and (tid is None or tid < 0)):
            raise ValueError(f"{table_url}: line {line}: TRACK_ID must be a whole number from 0 (or empty, a spot "
                             "in no track) and POSITION_X, POSITION_Y finite numbers, got "
                             f"{[cells[at[c]] for c in ('TRACK_ID', 'POSITION_X', 'POSITION_Y')]}")
        if radius is None or (disc and radius <= 0):
            raise ValueError(f"{table_url}: line {line}: RADIUS must be a positive number for params.mark 'disc', "
                             f"got {cells[at['RADIUS']]!r}")
        if frame is None or not 0 <= frame < movie.frames:
            bad_frames.append(f"line {line}: {cells[at['FRAME']]}")
            continue
        spots.append((frame, tid, y / sy, x / sx, radius / sy, radius / sx))
    if bad_frames:
        raise ValueError(f"{table_url}: FRAME is read as the 0-based frame of the movie (a whole number, 0.."
                         f"{movie.frames - 1}), and {len(bad_frames)} of the {len(rows)} rows are not "
                         f"({_some(bad_frames)}). A table of another movie is not read")
    _same_movie(table_url, movie, header, units, rows)
    h, w = movie.height, movie.width
    pixels = [(math.floor(s[2] + 0.5), math.floor(s[3] + 0.5)) for s in spots]
    outside = [p for p in pixels if not (0 <= p[0] < h and 0 <= p[1] < w)]
    if outside and params.get("outside") is None:
        ys, xs = [p[0] for p in pixels], [p[1] for p in pixels]
        raise ValueError(f"{table_url}: {len(outside)} of the {len(spots)} spots lie outside the frame of {name!r}, "
                         f"{h} rows by {w} columns: with a pixel of {sy:g} by {sx:g} (y, x) in the unit of the "
                         f"positions the table's rows span {min(ys)}..{max(ys)} and its columns {min(xs)}..{max(xs)}"
                         ". Positions are not shifted or clipped. Where these are spots at the frame's edge (a row "
                         f"or column just past it), set params.outside to one of {list(OUTSIDE)}: 'skip' leaves "
                         "their pixels out of the label. Where the spans are far off the frame, the table is of "
                         "another movie or of another pixel size (params.pixel_size)")
    untracked = [s for s in spots if s[1] is None]
    if untracked and params.get("untracked") is None:
        raise ValueError(f"{table_url}: {len(untracked)} of the {len(spots)} spots have an empty TRACK_ID (spots in "
                         f"no track, on the frames {_runs([s[0] for s in untracked])}) and so no id to mark; set "
                         f"params.untracked to one of {list(UNTRACKED)} ('skip' leaves them out of the label)")
    tracked = [s for s in spots if s[1] is not None]
    if not tracked:
        raise ValueError(f"{table_url}: none of the {len(spots)} spots is in a track (every TRACK_ID is empty); "
                         "the label marks track ids")
    top = max(s[1] for s in tracked) + 1
    if top > 4294967295:
        raise ValueError(f"{table_url}: TRACK_ID {top - 1} does not fit a 32-bit label")
    by_frame: dict[int, list[tuple[int, float, float, float, float]]] = {}
    for frame, tid, y, x, ry, rx in tracked:
        by_frame.setdefault(frame, []).append((tid + 1, y, x, ry, rx))
    return _Spots(movie.shape, np.dtype(np.uint16 if top <= 65535 else np.uint32), movie.voxel_size_nm, by_frame,
                  disc)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mark, untracked = params.get("mark"), params.get("untracked")
    if mark is not None and mark not in MARKS:
        raise ValueError(f"params.mark must be one of {list(MARKS)} or left out ('point'), got {mark!r}")
    if params.get("outside") is not None and params["outside"] not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {list(OUTSIDE)} or left out (a spot outside the frame is "
                         f"refused), got {params['outside']!r}")
    if untracked is not None and untracked not in UNTRACKED:
        raise ValueError(f"params.untracked must be one of {list(UNTRACKED)} or left out (a spot in no track is "
                         f"refused), got {untracked!r}")
    tables = [u for u in src.urls if _file_name(u).lower().endswith(".csv")]
    movies = [u for u in src.urls if _file_name(u).lower().endswith((".tif", ".tiff"))]
    if len(movies) != 1 or len(tables) > 1 or len(tables) + len(movies) != len(src.urls):
        raise ValueError("urls must be one movie (.tif or .tiff, the raw) or one TrackMate spots table (.csv) and "
                         f"its movie (a label), got {len(movies)} movie(s), {len(tables)} table(s) and "
                         f"{len(src.urls) - len(movies) - len(tables)} other(s): {list(src.urls)}")
    label_only = [k for k in ("mark", "pixel_size", "untracked", "outside") if params.get(k) is not None]
    if not tables and label_only:
        raise ValueError(f"params {label_only} are for the label form (urls: a spots table and the movie); the urls "
                         "name a movie alone")
    if tables:
        # a table is of the movie whose name it starts with: 'Image22#2-driftcorrected-spots.csv' of
        # 'Image22#2-driftcorrected.tif'. Checked before anything is read: the movies of a dataset have the same
        # frames, so the table of another movie would fit it and mark spots that are not there
        stem, table = _stem(_file_name(movies[0])), _file_name(tables[0])
        if not table.startswith(stem) or table[len(stem):len(stem) + 1].isalnum():
            raise ValueError(f"the table {table!r} is not of the movie {_file_name(movies[0])!r}: a TrackMate spots "
                             f"table is named after its movie, {stem + '-spots.csv'!r} here, and that is the one to "
                             f"bind. The urls are {list(src.urls)}")
    movie = _Movie(movies[0], io)
    return _spots(tables[0], movie, io, params) if tables else movie
