"""A label only: the cells of one timepoint of linajea ground-truth track tables, marked on the grid of a Zarr v3
array inside a zip (an OME-Zarr 0.5 image level), as `zyx` instance ids.

A track table is text without a header, one cell at one timepoint per line, separated by tabs:

    time  z  y  x  cell_id  parent_id  track_id        (7 columns; or the first 5 only)
    0     1351.409287  245.755915  1067.819614  160768  -1  0

`urls` are one or more tables and exactly one `<zip url>::<array dir>/zarr.json`, the Zarr v3 array the label pairs
with, in any order (the grid is the url that names a `zarr.json`). Of the store two documents are read and never a
chunk: the array's `zarr.json` for its shape, and the image group's one directory up for the axes and the
`coordinateTransformations` of that array (`attributes.ome.multiscales`). The table's z, y, x are coordinates of the
space those transformations map voxels into, not voxel indices, so they are inverted:

    coordinate = scale * index + translation        (the group, per axis; a voxel's coordinate is its centre's)
    index      = floor((coordinate - translation) / scale + 0.5)

`params.t` picks the rows whose time is t, the 0-based index on the array's time axis. Each of them marks one voxel
with its cell_id (column 5); every other voxel is 0. parent_id and track_id are not painted. With `radius`, every
voxel within that many voxels of a cell's voxel is marked too (a ball). `read` paints only the region it is asked
for; nothing is kept between reads.
"""
import json
import math

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "linajea-track-points-zarr3-zip-i646"
TABLE_MAX = 64 << 20            # a row is 30 to 80 bytes; more than this is not one recording's ground truth
JSON_MAX = 4 << 20              # a zarr.json is a few kB
RADIUS_MAX = 512
ID_MAX = 2**32 - 1
LISTED = 60                     # arrays, or runs of timepoints, that an error lists at most
WIDTHS = (7, 5)                 # columns of a table: all seven, or time z y x id alone
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) with a length in nm
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
EXPECTED = ("this snippet reads a linajea track table: text without a header, one cell per line, tab-separated "
            "'time z y x cell_id parent_id track_id' (or the first five columns alone), time a whole number from 0, "
            "z y x numbers, the ids whole numbers and cell_id at least 1")
URLS = ("urls are one or more track tables and exactly one <zip url>::<array dir>/zarr.json, the Zarr v3 array "
        "whose grid the cells are marked on (the array the paired raw reads)")
Index = int | slice


def _table_bytes(io: IO, url: str) -> bytes:
    """A whole table: by range when it can be, so that a url that is not a table costs at most TABLE_MAX bytes, and
    staged when not (a deflated zip member, as figshare's gt_tracks.zip holds them)."""
    try:
        with io.open(url) as fh:
            data = fh.read(TABLE_MAX + 1)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            data = fh.read(TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one recording's cells; {EXPECTED}")
    return data


def _json(io: IO, url: str) -> dict:
    """A `zarr.json` member, staged whole: a document of a few kB is one request, and none when it is opened again
    (the labels of two timepoints of one array read the same two documents)."""
    with open(io.fetch(url), "rb") as fh:
        data = fh.read(JSON_MAX + 1)
    if len(data) > JSON_MAX:
        raise ValueError(f"{url}: more than {JSON_MAX} bytes, not a zarr.json")
    try:
        doc = json.loads(data)
    except ValueError:
        raise ValueError(f"{url}: not JSON: starts {data[:16]!r}; {URLS}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{url}: not a JSON object; {URLS}")
    return doc


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


class _Grid:
    """What the store says about one array: the zyx shape, the length of its time axis (None without one), and for
    each of z, y, x the `scale` and `translation` that take a voxel index to a coordinate."""

    def __init__(self, io: IO, url: str) -> None:
        zip_url, _, member = url.partition("::")
        directory = member[:-len("zarr.json")].strip("/")
        self.url = url
        names = set(io.list(zip_url))
        nodes = {n[:-len("zarr.json")].rstrip("/") for n in names if n == "zarr.json" or n.endswith("/zarr.json")}
        parents = {n[:i] for n in nodes for i, ch in enumerate(n) if ch == "/"} | ({""} if nodes - {""} else set())
        arrays = sorted(nodes - parents)                    # the nodes with no node below them
        offered = _some([f"{a}/zarr.json" for a in arrays]) if arrays else \
            "none (no <dir>/zarr.json member: not a Zarr v3 store" \
            + (", but it has .zarray members: Zarr v2, which this snippet does not read" if any(
                n.endswith(".zarray") for n in names) else "") + ")"
        if directory not in nodes:
            raise FileNotFoundError(f"{url}: no such member; {URLS}. Arrays of this zip: {offered}")
        meta = _json(io, url)
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            below = [f"{a}/zarr.json" for a in arrays if a.startswith(f"{directory}/" if directory else "")]
            raise ValueError(f"{url} is a {meta.get('node_type')!r} of zarr_format {meta.get('zarr_format')!r}, not "
                             f"a Zarr v3 array; {URLS}. Arrays below it: {_some(below)}")
        shape = meta.get("shape")
        if (not isinstance(shape, list) or not shape
                or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape)):
            raise ValueError(f"{url}: shape {shape!r} is not a list of positive integers")
        rank = len(shape)
        group, _, path = directory.rpartition("/")
        doc = f"{zip_url}::{group}/zarr.json" if group else f"{zip_url}::zarr.json"
        if not directory or group not in nodes:
            raise ValueError(f"{url}: there is no image group one directory above the array ({doc} is not a member "
                             "of the zip); its attributes.ome.multiscales hold the scale and translation that the "
                             "table's coordinates are read with, so the cells cannot be placed")
        attrs = _json(io, doc).get("attributes")
        attrs = attrs if isinstance(attrs, dict) else {}
        ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
        multiscales = ome.get("multiscales") if isinstance(ome.get("multiscales"), list) else []
        found, paths = None, []
        for ms in multiscales:
            for ds in (ms.get("datasets") or []) if isinstance(ms, dict) else []:
                if isinstance(ds, dict):
                    paths.append(str(ds.get("path")))
                    if found is None and str(ds.get("path")).strip("/") == path:
                        found = (ms, ds)
        if found is None:
            raise ValueError(f"{doc}: attributes.ome.multiscales list no dataset {path!r} (they list: "
                             f"{_some(paths)}); the scale and translation of {url} come from there, so the cells "
                             "cannot be placed")
        image, dataset = found
        axes = image.get("axes") if isinstance(image.get("axes"), list) else []
        letters = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in axes]
        units = [a.get("unit") if isinstance(a, dict) else None for a in axes]
        if (len(letters) != rank or len(set(letters)) != rank or any(n not in tuple("tczyx") for n in letters)
                or not {"z", "y", "x"} <= set(letters)):
            raise ValueError(f"{doc}: multiscales axes {letters} are not {rank} distinct axes named t, c, z, y, x "
                             f"with z, y and x among them, one per dimension of the array {shape}; the table gives "
                             "each cell a z, a y and an x")
        scale, shift, scaled = [1.0] * rank, [0.0] * rank, False
        for listed in (dataset.get("coordinateTransformations"), image.get("coordinateTransformations")):
            for tr in listed if isinstance(listed, list) else []:
                kind = tr.get("type") if isinstance(tr, dict) else None
                if kind == "identity":
                    continue
                values = tr.get(kind) if kind in ("scale", "translation") else None
                values = [_number(v) for v in values] if isinstance(values, list) else []
                if len(values) != rank or None in values:
                    raise ValueError(f"{doc}: coordinateTransformations entry {tr!r} of dataset {path!r} is not a "
                                     f"scale or a translation of {rank} numbers; nothing else is inverted")
                if kind == "scale":
                    scale = [a * v for a, v in zip(scale, values)]
                    shift = [b * v for b, v in zip(shift, values)]
                    scaled = True
                else:
                    shift = [b + v for b, v in zip(shift, values)]
        at = {a: i for i, a in enumerate(letters)}
        if not scaled or any(scale[at[a]] <= 0 for a in "zyx"):
            raise ValueError(f"{doc}: dataset {path!r} has no scale, or one that is not positive on z, y, x "
                             f"({[scale[at[a]] for a in 'zyx'] if scaled else 'no scale'}); the table's coordinates "
                             "are read with it, so the cells cannot be placed")
        if "t" in at and (scale[at["t"]] != 1 or shift[at["t"]] != 0):
            raise ValueError(f"{doc}: the time axis of dataset {path!r} has scale {scale[at['t']]:g} and translation "
                             f"{shift[at['t']]:g}; this snippet reads a table's time as the index on the array's "
                             "time axis, which is right only for scale 1 and translation 0")
        self.shape: tuple[int, int, int] = (shape[at["z"]], shape[at["y"]], shape[at["x"]])
        self.times: int | None = shape[at["t"]] if "t" in at else None
        self.stored = f"{''.join(letters)} {shape}"
        self.scale: tuple[float, ...] = tuple(scale[at[a]] for a in "zyx")
        self.shift: tuple[float, ...] = tuple(shift[at[a]] for a in "zyx")
        voxel = {a: scale[at[a]] * NM_PER_UNIT.get(str(units[at[a]]), 0.0) for a in "zyx"}
        self.voxel_nm: dict[str, float] | None = voxel if all(v > 0 for v in voxel.values()) else None


def _whole(text: str) -> int | None:
    """A whole number written as an integer or as a decimal without a fraction ('12', '12.0'); else None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return int(value) if math.isfinite(value) and value == math.floor(value) else None


def _coordinate(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Table:
    """Every row of one track table: its time, its z y x coordinates, its cell_id and its line number."""

    def __init__(self, io: IO, url: str) -> None:
        data = _table_bytes(io, url)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        times: list[int] = []
        ids: list[int] = []
        lines: list[int] = []
        coords: list[tuple[float, float, float]] = []
        width = 0
        for number, line in enumerate(text.split("\n"), 1):
            fields = line.split()
            if not fields:
                continue
            width = width or len(fields)
            time = _whole(fields[0])
            zyx = [_coordinate(v) for v in fields[1:4]]
            whole = [_whole(v) for v in fields[4:]]
            if len(fields) not in WIDTHS:
                found = f"it has {len(fields)} columns, not 7 or 5"
            elif len(fields) != width:
                found = f"it has {len(fields)} columns and the rows before it {width}"
            elif time is None or time < 0:
                found = f"its time {fields[0]!r} is not a whole number from 0"
            elif None in zyx:
                found = f"its z y x {fields[1:4]} are not three finite numbers"
            elif None in whole:
                found = f"its ids {fields[4:]} are not whole numbers"
            elif not 1 <= whole[0] <= ID_MAX:
                found = (f"its cell_id {whole[0]} is not from 1 to {ID_MAX}: 0 is the label's background, so a cell "
                         "with that id cannot be painted")
            else:
                times.append(time)
                coords.append((zyx[0], zyx[1], zyx[2]))
                ids.append(whole[0])
                lines.append(number)
                continue
            raise ValueError(f"{url} line {number}: {line.strip()[:120]!r}: {found}; {EXPECTED}")
        if not ids:
            raise ValueError(f"{url}: no rows; {EXPECTED}")
        self.url, self.columns = url, width
        self.times = np.array(times, np.int64)
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.ids = np.array(ids, np.int64)
        self.lines = np.array(lines, np.int64)

    def offered(self) -> str:
        """The timepoints the table has rows at, as runs: '0..361' or '50, 99..101, 150'."""
        values = np.unique(self.times).tolist()
        runs: list[str] = []
        first = last = values[0]
        for v in values[1:] + [None]:
            if v is not None and v == last + 1:
                last = v
                continue
            runs.append(str(first) if first == last else f"{first}..{last}")
            first = last = v
        return f"{_some(runs)} ({len(values)} timepoints, {len(self.ids)} rows)"


class _Points:
    """zyx instance ids: each cell's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tables are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, dtype: np.dtype, ids: np.ndarray,
                 at: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = dtype
        order = np.argsort(ids, kind="stable")                  # ascending ids: of two equally near, the lower wins
        self._ids = ids[order]
        self._z, self._y, self._x = (at[order, k] for k in range(3))
        self._radius = radius
        self.n_points = len(ids)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several cells takes the
        nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone, so a
        region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's cell
        for i in near.tolist():
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, y0), min(yc + reach + 1, y1)
            xa, xb = max(xc - reach, x0), min(xc + reach + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._ids[i]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out


def _is_grid(url: str) -> bool:
    """Whether a url names a `zarr.json`: the grid. A table is any other url."""
    path = url.partition("::")[2] if "::" in url else url.partition("?")[0]
    return path.rstrip("/").rpartition("/")[2] == "zarr.json"


def open_array(src: Source, io: IO) -> Array:
    t, radius = src.params.get("t"), src.params.get("radius", 0)
    if isinstance(t, bool) or not isinstance(t, int) or t < 0:
        raise ValueError(f"params.t must be the timepoint to mark, a 0-based whole number (the index on the array's "
                         f"time axis, the paired raw entry's t), got {t!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    grids = [u for u in src.urls if _is_grid(u)]
    tables = [u for u in src.urls if not _is_grid(u)]
    if len(grids) != 1 or not tables:
        raise ValueError(f"{NAME}: {URLS}; got {len(grids)} zarr.json url(s) and {len(tables)} other(s): "
                         f"{', '.join(src.urls) or 'no urls'}")
    if "::" not in grids[0]:
        raise ValueError(f"{NAME}: {grids[0]} is not a member of a zip; {URLS}. A store that is not a zip is not "
                         "read")
    if len(set(tables)) != len(tables):
        raise ValueError(f"{NAME}: a table is bound twice: {', '.join(tables)}")
    grid = _Grid(io, grids[0])
    read = [_Table(io, url) for url in tables]
    covered = "; ".join(f"{tb.url} has rows at t {tb.offered()}" for tb in read)
    if grid.times is not None and t >= grid.times:
        raise ValueError(f"params.t {t} is outside the {grid.times} timepoints of {grid.url} ({grid.stored}): "
                         f"0..{grid.times - 1}; {covered}")
    ids, coords, lines, owner = [], [], [], []
    for n, tb in enumerate(read):
        rows = np.flatnonzero(tb.times == t)
        if not rows.size:
            raise ValueError(f"{tb.url}: no rows at t {t}, so it marks nothing at this timepoint; {covered}. Bind a "
                             "table to the timepoints it has rows at")
        ids.append(tb.ids[rows])
        coords.append(tb.coords[rows])
        lines.append(tb.lines[rows])
        owner += [n] * rows.size
    cell, coord, line = np.concatenate(ids), np.concatenate(coords), np.concatenate(lines)

    def row(i: int) -> str:
        z, y, x = coord[i].tolist()
        return f"{read[owner[i]].url} line {int(line[i])} (cell_id {int(cell[i])}, z {z:g}, y {y:g}, x {x:g})"

    # A voxel's coordinate is its centre's (OME-Zarr), so a coordinate goes to the voxel whose centre is nearest.
    at = np.floor((coord - np.array(grid.shift)) / np.array(grid.scale) + 0.5)
    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(grid.shape)), axis=1))
    if outside.size:
        spans = ", ".join(f"{a} {s * -0.5 + b:g} to {s * (n - 0.5) + b:g}"
                          for a, s, b, n in zip("zyx", grid.scale, grid.shift, grid.shape))
        found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate("zyx"))
        raise ValueError(f"{outside.size} of the {len(cell)} rows at t {t} lie outside the grid of {grid.url} (zyx "
                         f"{list(grid.shape)}, scale {list(grid.scale)}, translation {list(grid.shift)}), the first "
                         f"{row(int(outside[0]))}. The grid covers the coordinates {spans}, and the rows at t {t} "
                         f"run {found}. A cell outside the grid is refused, not dropped: the table is not in the "
                         "coordinates of this array, or its columns are not time z y x")
    at = at.astype(np.int64)
    order = np.argsort(cell, kind="stable")
    twice = np.flatnonzero(cell[order][1:] == cell[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"cell_id {int(cell[a])} is on two rows at t {t}: {row(a)} and {row(b)}; an id names one "
                         "cell, so the tables bound together must not repeat one at a timepoint")
    flat = (at[:, 0] * grid.shape[1] + at[:, 1]) * grid.shape[2] + at[:, 2]
    order = np.argsort(flat, kind="stable")
    twice = np.flatnonzero(flat[order][1:] == flat[order][:-1])
    if twice.size:
        a, b = int(order[twice[0]]), int(order[twice[0] + 1])
        raise ValueError(f"two cells at t {t} fall in one voxel, zyx {at[a].tolist()}: {row(a)} and {row(b)}; a "
                         "voxel holds one id, so one of them would be lost")
    # the type of every timepoint of the same tables: their largest cell_id decides it, not this timepoint's
    dtype = np.dtype("uint16" if max(int(tb.ids.max()) for tb in read) <= 65535 else "uint32")
    return _Points(grid.shape, grid.voxel_nm, dtype, cell, at, radius)
