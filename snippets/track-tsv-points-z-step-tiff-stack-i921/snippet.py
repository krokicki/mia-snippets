"""A label only: the cells of one frame of a track table with a header line, whose z is not a plane index, marked on
the grid of the TIFF z-stack of that frame, as `zyx` instance ids.

The table is tab-separated text whose first line names its columns, one cell at one frame per line after it:

    t    z      y      x      cell_id  parent_id  track_id  radius  name  div_state
    0    95.0   215.0  255.0  0        -1         0         13.5    AB    1

(`tracks.txt` and `tracks_polar_bodies.txt` of Zenodo 6460303, the CSV copies of its MaMuT files.) Read by name are
`t`, `z`, `y`, `x`, `cell_id` and, for a ball of the row's own size, `radius`; any other column is not read.

`urls` are the table and the stack, in either order, told apart by their first bytes. Of the stack only the IFDs are
read (its planes, rows and columns), never a pixel. `t` counts frames from 0 and is the number in the stack's file
name (`..._t000.tif`), which is where `params.t` defaults to.

`y` and `x` are a row and a column of the stack. `z` is not a plane: all three coordinates are in pixels of the
plane, the planes lie `params.z_step` of them apart (5 here: 0.75 um planes of 0.15 um pixels), and the table
numbers the planes from `params.first_plane` (1 by default, as StarryNite and AceTree count them, which is where
these tables come from; measured on the pixels). So a cell's plane is `z / z_step - first_plane`, and plane, row and
column are each rounded to the nearest whole number. Neither file states the step: it is the binding's.

A cell marks one voxel with `cell_id + 1` (a `cell_id` of 0 is a cell, and 0 is the label's background); every other
voxel is 0. With `radius`, every voxel within that many pixels of a cell's voxel is marked too; with `radius_scale`,
every voxel within that many times the row's own `radius`. A ball is round in the table's space: a plane away is
`z_step` pixels away. `read` paints only the region it is asked for; nothing is kept between reads.
"""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "track-tsv-points-z-step-tiff-stack-i921"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}      # tifffile letter -> zyx
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "micron": 1e3,
      "micrometer": 1e3, "mm": 1e6}                              # ImageJ and OME length units
TABLE_MAX = 64 << 20            # a row is about 50 bytes; more than this is not one recording's tracks
ID_MAX = 2**32 - 2              # cell_id + 1 must fit uint32
RADIUS_MAX = 512
SCALE_MAX = 8.0
STEP_MAX = 1000.0               # table units from one plane to the next: beyond this a z is not a position in pixels
STEPS = 20                      # the whole steps an error tries on the table's z values
PROBE = 1 << 16                 # bytes in which a table's header line is looked for before the rest is read
LISTED = 40                     # runs of frames, or names, that an error lists at most
NEEDED = ("t", "z", "y", "x", "cell_id")
FRAME = re.compile(r"_t([0-9]+)\.[A-Za-z0-9.]+$")               # mskcc_confocal_s1_t000.tif
READS = ("this snippet reads a track table (tab-separated text whose first line names the columns, among them t, z, "
         "y, x and cell_id, as 't z y x cell_id parent_id track_id radius name div_state'; one cell at one frame per "
         "line) and the TIFF z-stack of one frame")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _name(url: str) -> str:
    """The file's name: a zip member's, or a plain url's without its query."""
    path = url.partition("::")[2] if "::" in url else url.partition("?")[0]
    return path.rsplit("/", 1)[-1]


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _whole(text: str) -> int | None:
    """A whole number written as an integer or as a decimal without a fraction ('12', '12.0'); else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if math.isfinite(value) and value == math.floor(value) else None


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """What the stack's header says: OME PhysicalSize*, or ImageJ's unit with X/YResolution and spacing; None when
    it says nothing. The same rule as tiff-zip-member-timepoint, so the label reports what the raw reports."""
    out: dict[str, float] = {}
    if tif.is_ome:
        image = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        pixels = (image[0] if isinstance(image, list) else image)["Pixels"]
        for a in "zyx":
            size, unit = pixels.get(f"PhysicalSize{a.upper()}"), pixels.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if size and unit in NM:
                out[a] = float(size) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        if tif.imagej_metadata.get("spacing"):
            out["z"] = float(tif.imagej_metadata["spacing"]) * scale
    return out or None


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """(planes, rows, columns) of a TIFF stack and its voxel size, from its header: tifffile's first series without
    its axes of length 1, which must be a z axis (Z, or the I and Q of pages that say nothing more), Y and X."""
    with tifffile.TiffFile(fh) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        if "".join(AXIS.get(a, "?") for a, _ in kept) != "zyx":
            raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)}; the stack must be the "
                             "planes of one grey channel at one frame (zyx, one file per frame, as "
                             "tiff-zip-member-timepoint reads it for the raw): the table gives each cell a z, a y "
                             "and an x")
        return (kept[0][1], kept[1][1], kept[2][1]), _voxel_size(tif)


def _columns(line: str, where: str, url: str) -> list[str]:
    """The column names of a header line, which must name each of NEEDED once."""
    columns = [c.strip() for c in line.rstrip("\r").split("\t")]
    if not all(c in columns for c in NEEDED) or len(set(columns)) != len(columns):
        headerless = all(_finite(c) is not None for c in line.split()[:5])
        raise ValueError(
            f"{url}: {where} is {line.strip()[:160]!r}, which is not a header line naming the columns "
            f"{', '.join(NEEDED)} once each, separated by tabs (it names: "
            f"{_some([repr(c[:40]) for c in columns])}); {READS}"
            + (". This file starts with numbers: a table without a header line is another format (linajea's "
               "'time z y x cell_id parent_id track_id' is read by linajea-track-points-zarr3-zip-i646)"
               if headerless else ""))
    return columns


class _Table:
    """Every row of one track table: its frame, its z y x, its cell_id, its line number, and the text of its
    `radius` when the table has that column."""

    def __init__(self, fh: BinaryIO, url: str) -> None:
        data = fh.read(PROBE)
        start = data.lstrip(b"\xef\xbb\xbf\r\n\t ")
        if b"\n" in start:            # the header line is whole: a file that is no table is refused before it is read
            _columns(start[:start.index(b"\n")].decode("utf-8", "replace"), "the first line", url)
        data += fh.read(TABLE_MAX + 1 - len(data))
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one recording's cells; {READS}")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {READS}") from None
        lines = text.split("\n")
        first = next((n for n, line in enumerate(lines) if line.strip()), None)
        if first is None:
            raise ValueError(f"{url}: the file is empty; {READS}")
        self.url = url
        self.columns: list[str] = _columns(lines[first], f"line {first + 1}", url)
        at = [self.columns.index(c) for c in NEEDED]
        radius_at = self.columns.index("radius") if "radius" in self.columns else None
        width = len(self.columns)
        times: list[int] = []
        ids: list[int] = []
        numbers: list[int] = []
        coords: list[tuple[float, float, float]] = []
        radii: list[str] = []
        for number, line in enumerate(lines[first + 1:], first + 2):
            fields = line.rstrip("\r").split("\t")
            if fields == [""]:
                continue
            if len(fields) != width:
                found = f"it has {len(fields)} tab-separated fields and the header {width} columns"
            else:
                time, cell = _whole(fields[at[0]]), _whole(fields[at[4]])
                z, y, x = (_finite(fields[k]) for k in at[1:4])
                if time is None or time < 0:
                    found = f"its t {fields[at[0]]!r} is not a whole number from 0"
                elif z is None or y is None or x is None:
                    found = f"its z y x {[fields[k] for k in at[1:4]]} are not three finite numbers"
                elif cell is None or not 0 <= cell <= ID_MAX:
                    found = f"its cell_id {fields[at[4]]!r} is not a whole number from 0 to {ID_MAX}"
                else:
                    times.append(time)
                    coords.append((z, y, x))
                    ids.append(cell)
                    numbers.append(number)
                    radii.append(fields[radius_at] if radius_at is not None else "")
                    continue
            raise ValueError(f"{url} line {number}: {line.strip()[:160]!r}: {found}; {READS}")
        if not ids:
            raise ValueError(f"{url}: a header line ({', '.join(self.columns)}) and no rows; {READS}")
        self.has_radius = radius_at is not None
        self.times = np.array(times, np.int64)
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.ids = np.array(ids, np.int64)
        self.lines = np.array(numbers, np.int64)
        self.radii = radii

    def offered(self) -> str:
        """The frames the table has rows at, as runs: '0..378' or '50, 99..101, 150'."""
        values = np.unique(self.times).tolist()
        runs: list[str] = []
        first = last = values[0]
        for v in values[1:] + [None]:
            if v is not None and v == last + 1:
                last = v
                continue
            runs.append(str(first) if first == last else f"{first}..{last}")
            first = last = v
        return f"{_some(runs)} ({len(values)} frames, {len(self.ids)} rows)"

    def depths(self) -> str:
        """What the z column holds over all rows: its range, and the largest whole step its values are multiples
        of, which is where a z_step shows when the positions were set a plane at a time."""
        z = self.coords[:, 0]
        text = f"its z runs {z.min():g} to {z.max():g} over {len(z)} rows"
        for k in range(STEPS, 1, -1):
            on = int(np.count_nonzero(np.mod(z, k) == 0))
            if on >= 0.9 * len(z):
                return f"{text}, {on} of them multiples of {k}"
        return f"{text}, which are not multiples of one whole number from 2 to {STEPS}"


class _Points:
    """zyx instance ids: each cell's value at its voxel, or in a ball around it; every other voxel 0. A ball is
    round in the table's space, where a row or a column is 1 and a plane is `step`."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, dtype: np.dtype,
                 values: np.ndarray, at: np.ndarray, radii: np.ndarray, step: float) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = dtype
        order = np.argsort(values, kind="stable")               # ascending: of two equally near, the lower wins
        self._values = values[order]
        self._z, self._y, self._x = (at[order, k] for k in range(3))
        self._step = step
        self._r2 = radii[order] ** 2                            # a cell's ball: squared distance <= radius squared
        self._reach = np.floor(radii[order]).astype(np.int64)   # the furthest row or column a cell reaches
        self._deep = np.floor(radii[order] / step).astype(np.int64) + 1   # at least the furthest plane it reaches
        self.n_points = len(values)

    def _paint(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k into `out`, which is zeros and stands at row y0 and column x0 of the plane. A voxel inside
        several balls takes the cell whose voxel is nearest, and the lower value of two equally near: each voxel is
        decided alone, so a region reads as the same voxels of the whole array."""
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        r = self._reach
        near = np.flatnonzero((np.abs(self._z - k) <= self._deep) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return
        # the part of `out` that these cells reach: the distances are kept for that part only, not for a whole plane
        top = max(int((self._y[near] - r[near]).min()), y0)
        left = max(int((self._x[near] - r[near]).min()), x0)
        bottom = min(int((self._y[near] + r[near]).max()) + 1, y1)
        right = min(int((self._x[near] + r[near]).max()) + 1, x1)
        if top >= bottom or left >= right:
            return
        part = out[top - y0:bottom - y0, left - x0:right - x0]
        best = np.full(part.shape, np.inf)                               # squared distance to the voxel's cell
        for i in near.tolist():                                          # values ascend: the lower first
            yc, xc, r2 = int(self._y[i]), int(self._x[i]), float(self._r2[i])
            dz = ((int(self._z[i]) - k) * self._step) ** 2               # the plane's squared distance, in pixels
            if dz > r2:
                continue
            reach = math.isqrt(int(r2 - dz)) + 1        # at least the ball's radius on this plane: `take` decides
            ya, yb = max(yc - reach, top), min(yc + reach + 1, bottom)
            xa, xb = max(xc - reach, left), min(xc + reach + 1, right)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * yy + xx * xx) + dz                # a voxel's distance is the same in whatever region
            ys, xs = slice(ya - top, yb - top), slice(xa - left, xb - left)
            take = (d <= r2) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            part[ys, xs][take] = self._values[i]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                self._paint(out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                self._paint(box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def _check_sample(table: str, stack: str) -> None:
    """A table at `<sample>/tracks/<file>` and a stack at `<sample'>/images/<file>` of one zip (the layout of Zenodo
    6460303) are of the same sample. Other layouts are not judged."""
    (zip_a, _, a), (zip_b, _, b) = table.partition("::"), stack.partition("::")
    sample_a, sample_b = a.rsplit("/", 2), b.rsplit("/", 2)
    if (zip_a == zip_b and len(sample_a) == 3 and len(sample_b) == 3 and sample_a[1] == "tracks"
            and sample_b[1] == "images" and sample_a[0] != sample_b[0]):
        raise ValueError(f"the table is of {sample_a[0]} and the stack of {sample_b[0]}: a sample's cells are marked "
                         f"on a stack of its own images folder ({sample_a[0]}/images/). Table {table}, stack {stack}")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    t, radius, scale = params.get("t"), params.get("radius"), params.get("radius_scale")
    step, first = params.get("z_step"), params.get("first_plane", 1)
    if t is not None and (isinstance(t, bool) or not isinstance(t, int) or t < 0):
        raise ValueError(f"params.t must be the frame to mark, a whole number from 0 (the table's t column, the "
                         f"number in the stack's file name), got {t!r}")
    if step is not None and (isinstance(step, bool) or not isinstance(step, (int, float))
                             or not math.isfinite(step) or not 0 < step <= STEP_MAX):
        raise ValueError(f"params.z_step must be a number above 0 and at most {STEP_MAX:g}: how far apart two "
                         "neighbouring planes are in the table's z, which is in pixels of the plane (the stack's "
                         f"plane spacing over its pixel size: 5 for 750 nm planes of 150 nm pixels), got {step!r}")
    if isinstance(first, bool) or first not in (0, 1):
        raise ValueError("params.first_plane must be 1 or 0, the number the table gives the stack's first plane: 1 "
                         "(the default) where planes are counted from 1, as StarryNite and AceTree count them, so "
                         f"that plane = z / z_step - 1; 0 where z / z_step is the plane itself. Got {first!r}")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int)
                               or not 0 <= radius <= RADIUS_MAX):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {RADIUS_MAX}, got {radius!r}")
    if scale is not None and (isinstance(scale, bool) or not isinstance(scale, (int, float))
                              or not math.isfinite(scale) or not 0 < scale <= SCALE_MAX):
        raise ValueError(f"params.radius_scale must be a number above 0 and at most {SCALE_MAX:g} (1 marks a ball of "
                         f"the row's own radius), got {scale!r}")
    if radius and scale is not None:
        raise ValueError(f"params.radius ({radius}) and params.radius_scale ({scale}) are both set; a cell's ball "
                         "has one size: a fixed number of pixels (radius) or a multiple of the row's own radius "
                         "(radius_scale)")
    urls = (f"{NAME}: the urls must be exactly two, one table and one TIFF stack, in either order; {READS}. One "
            "label per frame, and one table per label (the nuclei and the polar bodies of a sample are two tables "
            "with their own cell_ids)")
    if len(src.urls) != 2:
        raise ValueError(f"{urls}. Got {len(src.urls)}: {_some(list(src.urls))}")
    tables: list[_Table] = []
    grids: list[tuple[str, tuple[int, int, int], dict[str, float] | None]] = []
    starts: list[str] = []
    for url in src.urls:
        with _file(io, url) as fh:
            head = fh.read(4)
            starts.append(f"{url} starts {head!r}")
            fh.seek(0)
            if head in TIFF:
                grids.append((url, *_grid(fh, url)))
            elif not tables:                    # a second file that is not a TIFF is refused below, unread
                tables.append(_Table(fh, url))
    if len(tables) != 1 or len(grids) != 1:
        raise ValueError(f"{urls}. Got: {'; '.join(starts)}")
    table, (stack, shape, voxel) = tables[0], grids[0]
    _check_sample(table.url, stack)
    nz, ny, nx = shape

    # the steps that keep every row of the table inside the stack's planes: floor(z / step - first + 0.5) in 0..nz - 1
    low, high = float(table.coords[:, 0].min()), float(table.coords[:, 0].max())
    least = max(high, 0.0) / (nz + first - 0.5)
    if not first:
        fits = f"above {least:.3g}" + (f" and from {-2 * low:.3g}" if low < 0 else "")
    elif low > 0 and least < 2 * low:
        fits = f"above {least:.3g} and up to {2 * low:.3g}"
    else:
        fits = "of no size (its lowest z is before a first plane numbered 1, or its z span more planes than these)"
    offered = (f"{table.url}: {table.depths()}; {_name(stack)} has {nz} planes of {ny} rows and {nx} columns, and "
               f"with first_plane {first} every row of the table is on a plane of it for a z_step {fits}")
    if step is None:
        raise ValueError("params.z_step is not set. The table's z is not a plane of the stack: z, y and x are all in "
                         "pixels of the plane, and z_step is how many of them lie between two neighbouring planes "
                         "(plane = z / z_step - first_plane). Neither file states it: it is the stack's plane "
                         "spacing over its pixel size, from the record's voxel size (5 for 750 nm planes of 150 nm "
                         f"pixels), or 1 for a table whose z is in planes. {offered}")
    step = float(step)

    named = FRAME.search(_name(stack))
    covered = f"{table.url} has rows at t {table.offered()}"
    if t is None:
        if named is None:
            raise ValueError(f"params.t is not set and the stack's name {_name(stack)!r} does not end in _t<frame> "
                             f"before its extension, so the frame is not known; set params.t. {covered}")
        t = int(named.group(1))
    elif named is not None and int(named.group(1)) != t:
        raise ValueError(f"params.t is {t} and the stack {_name(stack)} is frame {int(named.group(1))}: the table's "
                         "t counts frames from 0, as the image file names do, so a frame's cells are marked on the "
                         f"stack of the same number. Leave t out (it is read from the name), or bind the stack "
                         f"whose name ends in _t{t:03d}. {covered}")
    rows = np.flatnonzero(table.times == t)
    if not rows.size:
        raise ValueError(f"{table.url}: no rows at t {t}, so it marks nothing on {_name(stack)}; {covered}. Bind a "
                         "frame the table has rows at (the tracks of a sample can end before its stacks do)")
    cell, coord, line = table.ids[rows], table.coords[rows], table.lines[rows]
    place = coord / np.array([step, 1.0, 1.0]) - np.array([float(first), 0.0, 0.0])    # plane, row, column
    at = np.floor(place + 0.5)                  # a voxel's centre is at its index: the nearest, a tie going up

    def row(i: int) -> str:
        z, y, x = coord[i].tolist()
        return f"line {int(line[i])} (cell_id {int(cell[i])}, z {z:g}, y {y:g}, x {x:g}: plane {place[i, 0]:g})"

    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(shape)), axis=1))
    if outside.size:
        found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate("zyx"))
        raise ValueError(f"{outside.size} of the {len(cell)} rows at t {t} of {table.url} lie outside the stack's "
                         f"{nz} planes of {ny} rows and {nx} columns ({_name(stack)}), the first "
                         f"{row(int(outside[0]))}. With z_step {step:g} and first_plane {first} a cell's plane is "
                         f"z / {step:g} - {first}, from 0 to {nz - 1}; y is a row from 0 to {ny - 1} and x a column "
                         f"from 0 to {nx - 1}, each rounded to the nearest; the rows at t {t} run {found}. A cell "
                         "outside the stack is refused, not dropped: z_step or first_plane is not this table's, or "
                         f"the table is not of this stack (another sample's). {offered}")
    at = at.astype(np.int64)
    order = np.argsort(cell, kind="stable")
    twice = np.flatnonzero(cell[order][1:] == cell[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"{table.url}: cell_id {int(cell[a])} is on two rows at t {t}: {row(a)} and {row(b)}; an id "
                         "names one cell at a frame")
    flat = (at[:, 0] * ny + at[:, 1]) * nx + at[:, 2]
    order = np.argsort(flat, kind="stable")
    twice = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"{table.url}: two cells at t {t} fall in one voxel, zyx {at[a].tolist()}: {row(a)} and "
                         f"{row(b)}; a voxel holds one id, so one of them would be lost")
    if scale is None:
        radii = np.full(len(cell), float(radius or 0))
    else:
        if not table.has_radius:
            raise ValueError(f"params.radius_scale is set, but {table.url} has no radius column (its columns: "
                             f"{', '.join(table.columns)}); leave radius_scale out, or set radius, a fixed number "
                             "of pixels")
        own = [_finite(table.radii[int(i)]) for i in rows]
        bad = next((n for n, v in enumerate(own) if v is None or v <= 0), None)
        if bad is not None:
            raise ValueError(f"{table.url}: the radius {table.radii[int(rows[bad])]!r} of {row(bad)} is not a number "
                             "above 0, so params.radius_scale has nothing to scale; leave it out, or set radius")
        radii = np.array(own, np.float64) * float(scale)
        if radii.max() > RADIUS_MAX:
            raise ValueError(f"{table.url}: with params.radius_scale {scale:g} the largest ball at t {t} has a "
                             f"radius of {radii.max():g} pixels, more than {RADIUS_MAX}; the radius column is not "
                             "in pixels of this stack, or the scale is too large")
    # the type of every frame of the same table: its largest cell_id decides it, not this frame's
    dtype = np.dtype("uint16" if int(table.ids.max()) + 1 <= 65535 else "uint32")
    return _Points(shape, voxel, dtype, cell + 1, at, radii, step)
