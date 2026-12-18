"""A label only: the cells of one frame of a ChemoTrack track table, marked on the grid of that frame of its movie, as
`yx` instance ids (the track id TID at each cell's pixel, 0 elsewhere).

The table is comma-separated text whose first line names its columns, one cell position per line after it:

    Nr,TID,PID,x (µm),y (µm),t (min)
    1,1,1,820.455,932.273,0.500

(`ChemoTrack/<condition>/tracks_csv/<date>/PosN.csv` of BioStudies S-BIAD3674.) Read by name are `TID`, `x (µm)`,
`y (µm)` and `t (min)`; `Nr` (the row's number) and `PID` (the point's number within its track) are not read.

`urls` are the table and its movie (`.../images/<date>/PosN.tif`), in either order, told apart by their first bytes.
The movie is a multi-page TIFF whose every page is one frame, whatever its header calls the pages (the deposit has
tifffile files without axes and ImageJ stacks that say `slices` or `frames`); the label has the shape of one page.

How a row gets its pixel was measured on the pixels of six movies, not taken from a header:

- page = t / frame_minutes - 1: the first page is t = 0.5 min;
- column = floor(x * px_per_um) + origin_x and row = floor(y * px_per_um) + origin_y, with 1.1 pixels per µm. The
  table's x = 0, y = 0 is not the movie's first pixel: the deposited movies are crops of different sizes and the
  origin differs from movie to movie (12, 1 in one, 1, 62 in another). No file states it, so `origin_x` and `origin_y`
  are required, and without them open measures the origin on the movie's pixels and raises an error that offers it.
"""
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "chemotrack-csv-track-points-tiff-movie-i1056"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
NEEDED = ("TID", "x (µm)", "y (µm)", "t (min)")
TABLE_MAX = 64 << 20            # a row is about 36 bytes; more than this is not one movie's tracks
ID_MAX = 2**32 - 1
PROBE = 1 << 16                 # bytes in which a table's header line is looked for before the rest is read
LISTED = 40                     # runs of frames, or names, that an error lists at most
PX_PER_UM = 1.1                 # measured: the mean cell image about the marks does not move across the field
FRAME_MINUTES = 0.5             # measured: the marks of t lie on the cells of page t / 0.5 - 1
ORIGIN_MAX = 4096
REACH = 100                     # pixels each way that a measured origin is looked for
BACKGROUND = 9                  # pages whose median is the still background
USED = 6                        # pages whose marks are laid on their cells
NEAR = 25                       # pixels: a second place further away than this is another place
CLEAR = 2.0                     # the best place must stand this many times higher over the median than the second
READS = ("this snippet reads a ChemoTrack track table (comma-separated text whose first line is 'Nr,TID,PID,x (µm),"
         "y (µm),t (min)'; one cell position per line) and the multi-page TIFF movie it was tracked on")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range (or the staged copy, when the raw's snippet fetched it), or staged whole when
    ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _runs(values: list[int]) -> str:
    """Whole numbers as runs: '0..119' or '3, 7..9'."""
    runs: list[str] = []
    first = last = values[0]
    for v in values[1:] + [None]:
        if v is not None and v == last + 1:
            last = v
            continue
        runs.append(str(first) if first == last else f"{first}..{last}")
        first = last = v
    return _some(runs)


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _columns(line: str, where: str, url: str) -> list[str]:
    """The column names of a header line, which must name each of NEEDED once. The unit's µ may be the micro sign
    or the Greek letter."""
    columns = [c.strip().replace("\u03bc", "\u00b5") for c in line.rstrip("\r").split(",")]
    if not all(columns.count(c) == 1 for c in NEEDED):
        raise ValueError(f"{url}: {where} is {line.strip()[:160]!r}, which is not a header line naming the columns "
                         f"{', '.join(NEEDED)} once each, separated by commas (it names: "
                         f"{_some([repr(c[:40]) for c in columns])}); {READS}")
    return columns


class _Table:
    """Every row of one track table: its TID, its x and y in µm, its t in minutes and its line number."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        data = fh.read(PROBE)
        start = data.lstrip(b"\xef\xbb\xbf\r\n\t ")
        if b"\n" in start:            # the header line is whole: a file that is no table is refused before it is read
            _columns(start[:start.index(b"\n")].decode("utf-8", "replace"), "the first line", url)
        data += fh.read(TABLE_MAX + 1 - len(data))
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one movie's tracks; {READS}")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not UTF-8 text: starts {data[:16]!r}; {READS}") from None
        lines = text.split("\n")
        first = next((n for n, line in enumerate(lines) if line.strip()), None)
        if first is None:
            raise ValueError(f"{url}: the file is empty; {READS}")
        self.url = url
        self.columns: list[str] = _columns(lines[first], f"line {first + 1}", url)
        at = [self.columns.index(c) for c in NEEDED]
        width = len(self.columns)
        ids: list[int] = []
        values: list[tuple[float, float, float]] = []
        numbers: list[int] = []
        for number, line in enumerate(lines[first + 1:], first + 2):
            fields = line.rstrip("\r").split(",")
            if fields == [""]:
                continue
            if len(fields) != width:
                found = f"it has {len(fields)} comma-separated fields and the header {width} columns"
            else:
                tid, x, y, t = (_number(fields[k]) for k in at)
                if tid is None or tid != math.floor(tid) or not 1 <= tid <= ID_MAX:
                    found = (f"its TID {fields[at[0]]!r} is not a whole number from 1 to {ID_MAX} (0 is the label's "
                             "background)")
                elif x is None or y is None:
                    found = f"its x and y {[fields[k] for k in at[1:3]]} are not two finite numbers"
                elif t is None or t <= 0:
                    found = f"its t {fields[at[3]]!r} is not a number of minutes above 0"
                else:
                    ids.append(int(tid))
                    values.append((x, y, t))
                    numbers.append(number)
                    continue
            raise ValueError(f"{url} line {number}: {line.strip()[:160]!r}: {found}; {READS}")
        if not ids:
            raise ValueError(f"{url}: a header line ({', '.join(self.columns)}) and no rows; {READS}")
        self.ids = np.array(ids, np.int64)
        self.x, self.y, self.t = (np.array(values, np.float64)[:, k] for k in range(3))
        self.lines = np.array(numbers, np.int64)

    def row(self, i: int) -> str:
        return (f"line {int(self.lines[i])} (TID {int(self.ids[i])}, x {self.x[i]:g} µm, y {self.y[i]:g} µm, "
                f"t {self.t[i]:g} min)")


def _pixel(um: np.ndarray, px_per_um: float) -> np.ndarray:
    """The whole pixel of a position in µm, before the origin is added. The table writes three decimals, so a
    position that they put just under a whole pixel (820.000 µm for 902 pixels) is that pixel."""
    return np.floor(um * px_per_um + 0.001 * px_per_um).astype(np.int64)


def _measure(tif: tifffile.TiffFile, shape: tuple[int, int], frames: np.ndarray, px: np.ndarray,
             py: np.ndarray) -> str:
    """Where the table's origin lies in the movie, measured on its pixels, as the part of an error that offers it.

    A cell of these phase-contrast movies has a body darker than the background it moves over. The background is
    the median of BACKGROUND pages spread over the movie, and a page's cells are what is darker than it. The marks
    of USED pages are laid on their page at every shift of up to REACH pixels: the mean darkness under the marks is
    highest at the shift that puts them on the bodies. The origin is the centre of that peak, and it is offered
    only when the peak stands clear of every other place."""
    n, (ny, nx) = len(tif.pages), shape
    if n < 3:
        return (f"the movie has {n} page(s), too few to tell cells from a still background, so the origin cannot be "
                "measured here")
    back = sorted({round(i * (n - 1) / (BACKGROUND - 1)) for i in range(BACKGROUND)})
    ground = np.median(np.stack([tif.pages[k].asarray() for k in back]).astype(np.float32), axis=0)
    have = np.unique(frames)
    used = [int(have[round(i * (len(have) - 1) / (USED - 1))]) for i in range(USED)] if len(have) > USED else have
    used = sorted({int(k) for k in used})
    padded = (ny + 2 * REACH, nx + 2 * REACH)       # no shift within REACH wraps around
    shifts = np.arange(-REACH, REACH + 1)
    score = np.zeros((len(shifts), len(shifts)))
    marks = 0
    for k in used:
        dark = np.zeros(padded, np.float32)
        dark[REACH:REACH + ny, REACH:REACH + nx] = np.clip(ground - tif.pages[k].asarray(), 0, None)
        at = (frames == k) & (px >= 0) & (px < nx) & (py >= 0) & (py < ny)
        dots = np.zeros(padded, np.float32)
        np.add.at(dots, (py[at] + REACH, px[at] + REACH), 1)
        # score[dy, dx] = the sum of dark[row + dy, column + dx] over the marks
        both = np.fft.irfft2(np.fft.rfft2(dark) * np.conj(np.fft.rfft2(dots)), s=padded)
        score += both[np.ix_(shifts, shifts)]
        marks += int(at.sum())
    if not marks:
        return "no row of the pages looked at lies on the movie's grid, so the origin cannot be measured here"
    score /= marks
    base = float(np.median(score))
    iy, ix = (int(v) for v in np.unravel_index(int(score.argmax()), score.shape))
    peak = float(score[iy, ix]) - base
    y0, y1, x0, x1 = max(iy - 12, 0), iy + 13, max(ix - 12, 0), ix + 13
    part = score[y0:y1, x0:x1] - base
    part = np.where(part >= 0.5 * peak, part, 0)                # the centre of the peak's upper half
    oy = float((part.sum(axis=1) * np.arange(y0, y0 + part.shape[0])).sum() / part.sum()) - REACH
    ox = float((part.sum(axis=0) * np.arange(x0, x0 + part.shape[1])).sum() / part.sum()) - REACH
    rest = score.copy()
    rest[max(iy - NEAR, 0):iy + NEAR + 1, max(ix - NEAR, 0):ix + NEAR + 1] = -np.inf
    second = float(rest.max()) - base
    clear = peak / second if second > 0 else math.inf
    how = (f"measured on pages {_some([str(k) for k in used])} ({marks} marks; background: the median of pages "
           f"{_some([str(k) for k in back])}): the mean darkness under the marks is {peak + base:.3g} with the origin "
           f"at x {ox:.1f}, y {oy:.1f}, {clear:.1f} times as far above the median of all shifts within {REACH} "
           f"pixels ({base:.3g}) as the best place more than {NEAR} pixels from it")
    edge = REACH - max(abs(ix - REACH), abs(iy - REACH)) < 12
    if peak <= 0 or clear < CLEAR or edge:
        return (f"no origin stands clear on the pixels ({how}; one is offered from {CLEAR:g} times, and not at the "
                f"edge of the {REACH} pixels searched), so this movie's origin has to be measured by hand: lay the "
                "marks of a frame on its page and shift them onto the cells")
    return (f"{how}. Set origin_x: {round(ox)} and origin_y: {round(oy)}, with that measurement as the reason in the "
            "binding")


class _Movie:
    """What the label needs of the movie: its pages (each one frame) and the rows and columns of one."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        self.url = url
        self.tif = tifffile.TiffFile(fh)
        pages = self.tif.pages
        self.frames = len(pages)
        first = pages[0]
        if len(first.shape) != 2 or first.dtype is None:
            raise ValueError(f"{url}: page 0 has shape {tuple(first.shape)}, axes {first.axes!r}; the movie must have "
                             "pages of y x pixels with one sample each (a grey frame per page): the label is the "
                             "grid of one page")
        kinds: dict[tuple[int, ...], list[int]] = {}
        for k in range(self.frames):
            kinds.setdefault(tuple(int(v) for v in pages[k].shape), []).append(k)
        if len(kinds) > 1:
            listed = "; ".join(f"{len(ks)} page(s) {shape} (first: page {ks[0]})" for shape, ks in kinds.items())
            raise ValueError(f"{url}: the pages are not the frames of one movie: {listed}")
        self.shape: tuple[int, int] = (int(first.shape[0]), int(first.shape[1]))


class _Points:
    """yx instance ids: each cell's TID at its pixel; every other pixel 0."""
    axes: str = "yx"
    access: str = "plane"       # a read costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None       # no file states it; px_per_um is the binding's

    def __init__(self, shape: tuple[int, int], dtype: np.dtype, values: np.ndarray, rows: np.ndarray,
                 columns: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        self._values, self._rows, self._columns = values, rows, columns
        self.n_points = len(values)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise ValueError(f"region {sorted(region)} names axes the array ({self.axes}) does not have")
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if out.size:
            dy, dx = self._rows - rows.start, self._columns - cols.start    # a point is read when it lies on the
            iy, ix = dy // rows.step, dx // cols.step                       # region's own rows and columns
            on = ((dy % rows.step == 0) & (iy >= 0) & (iy < len(rows))
                  & (dx % cols.step == 0) & (ix >= 0) & (ix < len(cols)))
            out[iy[on], ix[on]] = self._values[on]
        return out.reshape(shape)


def _params(params: dict) -> tuple[int | None, int | None, int | None, float, float, bool]:
    t, ox, oy = params.get("t"), params.get("origin_x"), params.get("origin_y")
    scale, step, drop = params.get("px_per_um"), params.get("frame_minutes"), params.get("drop_outside")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 0):
        raise ValueError(f"params.t must be the frame to mark, the 0-based page of the movie (the raw's t), got {t!r}")
    for name, v in (("origin_x", ox), ("origin_y", oy)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or abs(v) > ORIGIN_MAX):
            raise ValueError(f"params.{name} must be a whole number of pixels within {ORIGIN_MAX} of 0 (the "
                             f"{'column' if name == 'origin_x' else 'row'} of the movie at which the table's "
                             f"{name[-1]} = 0 lies; it may be negative), got {v!r}")
    for name, v, top in (("px_per_um", scale, 100.0), ("frame_minutes", step, 1440.0)):
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                              or not 0 < v <= top):
            raise ValueError(f"params.{name} must be a number above 0 and at most {top:g}, got {v!r}")
    if drop is not None and not isinstance(drop, bool):
        raise ValueError(f"params.drop_outside must be true or false, got {drop!r}")
    return (t, ox, oy, float(PX_PER_UM if scale is None else scale), float(FRAME_MINUTES if step is None else step),
            bool(drop))


def open_array(src: Source, io: IO) -> Array:
    t, ox, oy, scale, step, drop = _params(src.params)
    urls = (f"{NAME}: the urls must be exactly two, one track table and its movie, in either order; {READS}. One "
            "label per frame")
    if len(src.urls) != 2:
        raise ValueError(f"{urls}. Got {len(src.urls)}: {_some(list(src.urls))}")
    table: _Table | None = None
    movie: _Movie | None = None
    starts: list[str] = []
    handles: list[BinaryIO] = []
    try:
        for url in src.urls:
            fh = _file(io, url)
            handles.append(fh)
            head = fh.read(4)
            starts.append(f"{url} starts {head!r}")
            fh.seek(0)
            if head in TIFF:
                if movie is None:
                    movie = _Movie(fh, url)
            elif table is None:                 # a second file that is not a TIFF is refused below, unread
                table = _Table(fh, url)
        if table is None or movie is None or len(starts) != 2:
            raise ValueError(f"{urls}. Got: {'; '.join(starts)}")
        return _label(table, movie, t, ox, oy, scale, step, drop)
    finally:
        if movie is not None:
            movie.tif.close()
        for fh in handles:
            fh.close()


def _label(table: _Table, movie: _Movie, t: int | None, ox: int | None, oy: int | None, scale: float, step: float,
           drop: bool) -> Array:
    n, (ny, nx) = movie.frames, movie.shape
    grid = f"{movie.url} has {n} page(s) of {ny} rows and {nx} columns"

    # the frame of every row: page = t / frame_minutes - 1
    count = table.t / step
    frames = np.rint(count).astype(np.int64) - 1
    off = np.flatnonzero((np.abs(count - np.rint(count)) > 1e-3) | (frames < 0))
    if off.size:
        raise ValueError(f"{table.url}: {off.size} of {len(frames)} rows have a t that is not a whole number of "
                         f"frames of {step:g} min from the first (t = {step:g} min is page 0), the first "
                         f"{table.row(int(off[0]))}; the table's t run {table.t.min():g} to {table.t.max():g} min. "
                         "Set params.frame_minutes to the movie's frame interval, when it is another")
    covered = (f"{table.url} has rows at pages {_runs(np.unique(frames).tolist())} "
               f"(t {table.t.min():g} to {table.t.max():g} min, {len(frames)} rows, "
               f"{len(np.unique(table.ids))} tracks)")
    if int(frames.max()) >= n:
        raise ValueError(f"{covered}, and {grid}: the table's last frame is beyond the movie's last page, so the "
                         f"table is not of this movie, or params.frame_minutes ({step:g}) is not its frame interval")
    if t is None and n > 1:
        raise ValueError(f"params.t is not set: {grid}, every page one frame, and a label marks the cells of one; "
                         f"set t, the 0-based page (0..{n - 1}; the same t as the raw). {covered}")
    t = t or 0
    if t >= n:
        raise ValueError(f"params.t {t} is not a page of the movie: {grid}, so t is 0..{n - 1}. {covered}")
    rows = np.flatnonzero(frames == t)
    if not rows.size:
        raise ValueError(f"{table.url}: no rows at page {t} (t = {(t + 1) * step:g} min), so it marks nothing on "
                         f"that frame; {covered}. Bind a frame the table has rows at")

    px, py = _pixel(table.x, scale), _pixel(table.y, scale)
    if ox is None or oy is None:
        raise ValueError(f"params.origin_x and params.origin_y must both be set (got origin_x {ox!r}, origin_y "
                         f"{oy!r}): the column and the row of the movie at which the table's x = 0 and y = 0 lie. No "
                         "file states them and they differ from movie to movie (the deposited movies are crops of "
                         f"different sizes). {grid}; the table's x run {table.x.min():g} to {table.x.max():g} µm and "
                         f"its y {table.y.min():g} to {table.y.max():g} µm, which at {scale:g} pixels per µm are "
                         f"columns {int(px.min())}..{int(px.max())} and rows {int(py.min())}..{int(py.max())} before "
                         f"the origin is added. On the pixels: {_measure(movie.tif, movie.shape, frames, px, py)}")
    ids, column, row = table.ids[rows], px[rows] + ox, py[rows] + oy
    outside = (column < 0) | (column >= nx) | (row < 0) | (row >= ny)
    if outside.any() and not drop:
        first = int(np.flatnonzero(outside)[0])
        raise ValueError(f"{int(outside.sum())} of the {len(ids)} rows at page {t} of {table.url} lie outside the "
                         f"movie's {ny} rows and {nx} columns with origin_x {ox}, origin_y {oy} and {scale:g} pixels "
                         f"per µm, the first {table.row(int(rows[first]))} at column {int(column[first])}, row "
                         f"{int(row[first])}; the rows at page {t} run columns {int(column.min())}.."
                         f"{int(column.max())} and rows {int(row.min())}..{int(row.max())}. A cell outside the "
                         "movie is refused, not dropped: the origin or px_per_um is wrong, or the table is of "
                         "another movie. When the origin is measured and the cells lie beyond the deposited crop "
                         "(the cells were tracked on a larger image), set drop_outside: true to leave them unmarked, "
                         "or bind another frame")
    ids, column, row, rows = ids[~outside], column[~outside], row[~outside], rows[~outside]
    if not ids.size:
        raise ValueError(f"every row at page {t} of {table.url} lies outside the movie's {ny} rows and {nx} columns "
                         f"with origin_x {ox}, origin_y {oy}: nothing would be marked")
    order = np.argsort(ids, kind="stable")
    twice = np.flatnonzero(ids[order][1:] == ids[order][:-1])
    if twice.size:
        a, b = int(rows[order[twice[0]]]), int(rows[order[twice[0] + 1]])
        raise ValueError(f"{table.url}: TID {int(table.ids[a])} is on two rows at page {t}: {table.row(a)} and "
                         f"{table.row(b)}; a track has one position at a frame")
    flat = row * nx + column
    order = np.argsort(flat, kind="stable")
    twice = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"{table.url}: two cells at page {t} fall in one pixel, row {int(row[a])}, column "
                         f"{int(column[a])}: {table.row(int(rows[a]))} and {table.row(int(rows[b]))}; a pixel holds "
                         "one id, so one of them would be lost. Bind another frame")
    # the type of every frame of the same table: its largest TID decides it, not this frame's
    dtype = np.dtype("uint16" if int(table.ids.max()) <= 65535 else "uint32")
    return _Points(movie.shape, dtype, ids.astype(dtype), row, column)
