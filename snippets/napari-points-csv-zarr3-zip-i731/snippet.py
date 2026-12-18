"""A label only: the points of one napari points table (CSV), marked on the grid of a Zarr v3 array inside a zip
(an OME-Zarr 0.5 image level), as a `zyx` label.

A napari points table is comma-separated text whose first line names the columns:

    index,axis-0,axis-1,axis-2,pred_id,probability,class,validated
    11,99.0,236.65730473291782,382.54208161067385,41,0.5116705,1,False

Columns are placed by their names, so the tables of one dataset may carry different extra columns. `axis-0`, `axis-1`
and `axis-2` are a point's z, y, x as voxel indices of the array the table annotates (napari's data coordinates: a
whole number is the centre of a voxel), so no scale or translation is applied: a point marks the voxel
floor(coordinate + 0.5). The mark is the point's `class` column (`value: class`, the default) or its 1-based row
number (`value: row`); every other voxel is 0. No other column is read.

`urls` are exactly one table and exactly one `<zip url>::<array dir>/zarr.json`, the Zarr v3 array the label pairs
with, in either order (the grid is the url that names a `zarr.json`). Of the store two documents are read and never a
chunk: the array's `zarr.json` for its shape, and the image group's one directory up for the axis names and the
voxel size (`attributes.ome.multiscales`). With `radius` every voxel within that distance of a point's voxel is
marked too. `read` paints only the region it is asked for; nothing is kept between reads.
"""
import csv
import json
import math
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "napari-points-csv-zarr3-zip-i731"
TABLE_MAX = 64 << 20            # a row is 30 to 100 bytes; more than this is not one image's points
JSON_MAX = 4 << 20              # a zarr.json is a few kB
RADIUS_MAX = 512
ID_MAX = 2**32 - 1
LISTED = 60                     # arrays or columns that an error lists at most
AXES = ("axis-0", "axis-1", "axis-2")           # the columns of a point's z, y, x
VALUES = ("class", "row")
NM_PER_UNIT: dict[str, float] = {                # OME-Zarr space units (UDUNITS-2 names) with a length in nm
    "picometer": 1e-3, "angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6,
    "centimeter": 1e7, "decimeter": 1e8, "meter": 1e9,
}
EXPECTED = ("this snippet reads a napari points table: comma-separated text whose first line names the columns, "
            "'axis-0', 'axis-1' and 'axis-2' among them (a point's z, y, x in voxels of the array it annotates), and "
            "one point per line after it")
URLS = ("urls are exactly one points table (CSV) and exactly one <zip url>::<array dir>/zarr.json, the Zarr v3 "
        "array whose grid the points are marked on (the array the paired raw reads)")
Index = int | slice


def _table_bytes(io: IO, url: str) -> bytes:
    """A whole table: by range when it can be, so that a url that is not a table costs at most TABLE_MAX bytes, and
    staged when not (a deflated zip member, as the Zenodo zip this was written for holds them)."""
    try:
        with io.open(url) as fh:
            data = fh.read(TABLE_MAX + 1)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            data = fh.read(TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one image's points; {EXPECTED}")
    return data


def _json(io: IO, url: str) -> dict:
    """A `zarr.json` member, staged whole: a document of a few kB is one request, and none when it is opened again
    (the raw entry of the same array reads the same two documents)."""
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


def _scale(rank: int, transforms: list[object]) -> list[float] | None:
    """The product of the `scale` transformations of a dataset and of its multiscale, one factor per axis; None when
    there is none or one of them is not `rank` numbers. A translation moves the image, not the voxel size."""
    scale, found = [1.0] * rank, False
    for listed in transforms:
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                values = [_number(v) for v in tr["scale"]] if isinstance(tr.get("scale"), list) else []
                if len(values) != rank or None in values:
                    return None
                scale, found = [a * v for a, v in zip(scale, values)], True
    return scale if found else None


class _Grid:
    """What the store says about one array: its z, y, x shape and, where its image group says so, the size of a
    voxel along each of them."""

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

        # The axes: the image group one directory up when its multiscales list this array (OME-Zarr), which also
        # gives the voxel size; otherwise the array's own dimension_names.
        group, _, path = directory.rpartition("/")
        doc = f"{zip_url}::{group}/zarr.json" if group else f"{zip_url}::zarr.json"
        found, said = None, f"{doc} is not a member of the zip"
        if directory and group in nodes:
            attrs = _json(io, doc).get("attributes")
            attrs = attrs if isinstance(attrs, dict) else {}
            ome = attrs.get("ome") if isinstance(attrs.get("ome"), dict) else attrs
            multiscales = ome.get("multiscales") if isinstance(ome.get("multiscales"), list) else []
            paths = []
            for ms in multiscales:
                for ds in (ms.get("datasets") or []) if isinstance(ms, dict) else []:
                    if isinstance(ds, dict):
                        paths.append(str(ds.get("path")))
                        if found is None and str(ds.get("path")).strip("/") == path:
                            found = (ms, ds)
            said = f"the multiscales of {doc} list no dataset {path!r} (they list: {_some(paths)})"
        scale = None
        if found is not None:
            image, dataset = found
            axes = image.get("axes") if isinstance(image.get("axes"), list) else []
            letters = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in axes]
            units = [a.get("unit") if isinstance(a, dict) else None for a in axes]
            source = f"the multiscales axes of {doc}"
            scale = _scale(rank, [dataset.get("coordinateTransformations"), image.get("coordinateTransformations")])
        else:
            named = meta.get("dimension_names")
            letters = [str(n).lower() for n in named] if isinstance(named, list) else []
            units = [None] * len(letters)
            source = f"the dimension_names of {url} ({said})"
        if (len(letters) != rank or len(set(letters)) != rank or any(n not in tuple("tczyx") for n in letters)
                or not {"z", "y", "x"} <= set(letters)):
            raise ValueError(f"{source} are {letters}: not {rank} distinct axes named t, c, z, y, x with z, y and x "
                             f"among them, one per dimension of the array {shape}; the table gives each point a z, "
                             "a y and an x, so the points cannot be placed")
        at = {a: i for i, a in enumerate(letters)}
        self.shape: tuple[int, int, int] = (shape[at["z"]], shape[at["y"]], shape[at["x"]])
        self.stored = f"{''.join(letters)} {shape}"
        sizes = [scale[at[a]] for a in "zyx"] if scale is not None else []
        self.sizes: tuple[float, ...] | None = tuple(sizes) if sizes and all(s > 0 for s in sizes) else None
        voxel = {a: s * NM_PER_UNIT.get(str(units[at[a]]), 0.0) for a, s in zip("zyx", self.sizes or ())}
        self.voxel_nm: dict[str, float] | None = voxel if voxel and all(v > 0 for v in voxel.values()) else None


def _whole(text: str) -> int | None:
    """A whole number written as an integer or as a decimal without a fraction ('2', '2.0'); else None."""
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
    """Every point of one table: its z y x, the value it paints (its class, or its row number) and its line."""

    def __init__(self, io: IO, url: str, value: str) -> None:
        data = _table_bytes(io, url)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        header: list[str] | None = None
        where: list[int] = []                   # the header's positions of axis-0, axis-1, axis-2
        painted = -1                            # and of the class column, when classes are painted
        values: list[int] = []
        lines: list[int] = []
        coords: list[tuple[float, float, float]] = []
        reader = csv.reader(StringIO(text, newline=""))
        while True:
            try:
                fields = next(reader)
            except StopIteration:
                break
            except csv.Error as e:
                raise ValueError(f"{url} line {reader.line_num}: not CSV ({e}); {EXPECTED}") from None
            cells, number = [f.strip() for f in fields], reader.line_num
            if not any(cells):
                continue                        # a blank line
            if header is None:
                header = cells
                columns = f"its columns are: {_some([repr(c) for c in cells])}"
                more = sorted({c for c in cells if c.startswith("axis-") and c[5:].isdigit()} - set(AXES))
                missing = [a for a in AXES if cells.count(a) != 1]
                if missing:
                    raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                                     f"{' and '.join(repr(a) for a in missing)}; {columns}. {EXPECTED}")
                if more:
                    raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: its "
                                     f"points have {3 + len(more)} dimensions, and this snippet marks points of "
                                     f"three (z, y, x) on a zyx grid; {columns}")
                where = [cells.index(a) for a in AXES]
                if value == "class":
                    if cells.count("class") != 1:
                        raise ValueError(f"{url} line {number}: params.value is 'class' (the default) and the table "
                                         f"does not have exactly one column 'class'; {columns}. With params.value: "
                                         "row a point paints its 1-based row number, which needs no column")
                    painted = cells.index("class")
                continue
            row = len(values) + 1
            zyx = [_coordinate(cells[k]) if k < len(cells) else None for k in where]
            if len(cells) != len(header):
                found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
            elif None in zyx:
                found = f"its axis-0, axis-1, axis-2 {[cells[k] for k in where]} are not three finite numbers"
            elif value == "class" and not 1 <= (_whole(cells[painted]) or 0) <= ID_MAX:
                found = (f"its class {cells[painted]!r} is not a whole number from 1 to {ID_MAX}: 0 is the label's "
                         "background, so a point of that class cannot be painted (params.value: row paints row "
                         "numbers and does not read the class)")
            else:
                values.append(_whole(cells[painted]) if value == "class" else row)
                coords.append((zyx[0], zyx[1], zyx[2]))
                lines.append(number)
                continue
            raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {EXPECTED}")
        if header is None:
            raise ValueError(f"{url}: no lines, so no column names; {EXPECTED}")
        self.url, self.columns = url, header
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.values = np.array(values, np.int64)
        self.lines = np.array(lines, np.int64)


class _Points:
    """A zyx label: each point's value at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, dtype: np.dtype,
                 values: np.ndarray, at: np.ndarray, radius: int, weights: tuple[float, float]) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = dtype
        self._values = values
        self._z, self._y, self._x = (at[:, k] for k in range(3))
        self._radius = radius
        self._wz, self._wy = weights            # the length of a voxel along z and along y, in voxels of x
        self.n_points = len(values)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxel centres, and the earlier row of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r, wz, wy = self._radius, self._wz, self._wy
        ry = int(r / wy) + 1                                             # no row further than this is in reach
        near = np.flatnonzero((np.abs(self._z - k) * wz <= r) & (self._y >= y0 - ry) & (self._y < y1 + ry)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.inf)                                # squared distance to the voxel's point
        for i in near.tolist():                                          # in row order: the earlier row keeps a tie
            dz, yc, xc = (int(self._z[i]) - k) * wz, int(self._y[i]), int(self._x[i])
            ya, yb = max(yc - ry, y0), min(yc + ry + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * wy) ** 2 + xx.astype(np.float64) ** 2 + dz * dz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._values[i]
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
    """Whether a url names a `zarr.json`: the grid. The table is any other url."""
    path = url.partition("::")[2] if "::" in url else url.partition("?")[0]
    return path.rstrip("/").rpartition("/")[2] == "zarr.json"


def open_array(src: Source, io: IO) -> Array:
    value, radius = src.params.get("value", "class"), src.params.get("radius", 0)
    if value not in VALUES:
        raise ValueError(f"params.value must be 'class' (a point paints the whole number of its 'class' column; the "
                         f"default) or 'row' (it paints its 1-based row number), got {value!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    grids = [u for u in src.urls if _is_grid(u)]
    tables = [u for u in src.urls if not _is_grid(u)]
    if len(grids) != 1 or len(tables) != 1:
        raise ValueError(f"{NAME}: {URLS}; got {len(grids)} zarr.json url(s) and {len(tables)} other(s): "
                         f"{', '.join(src.urls) or 'no urls'}")
    if "::" not in grids[0]:
        raise ValueError(f"{NAME}: {grids[0]} is not a member of a zip; {URLS}. A store that is not a zip is not "
                         "read")
    grid = _Grid(io, grids[0])
    table = _Table(io, tables[0], value)
    coord, painted, line = table.coords, table.values, table.lines

    def row(i: int) -> str:
        z, y, x = coord[i].tolist()
        return (f"line {int(line[i])} (row {i + 1}, axis-0 {z:g}, axis-1 {y:g}, axis-2 {x:g}"
                + (f", class {int(painted[i])})" if value == "class" else ")"))

    # napari's data coordinates: a whole number is the centre of a voxel, so a point goes to the nearest centre.
    at = np.floor(coord + 0.5)
    outside = np.flatnonzero(np.any((at < 0) | (at >= np.array(grid.shape)), axis=1))
    if outside.size:
        found = ", ".join(f"{a} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, a in enumerate(AXES))
        spans = ", ".join(f"{a} -0.5 to {n - 0.5:g}" for a, n in zip(AXES, grid.shape))
        raise ValueError(f"{outside.size} of the {len(painted)} points of {table.url} lie outside the grid of "
                         f"{grid.url} (zyx {list(grid.shape)}, stored as {grid.stored}), the first {row(int(outside[0]))}. "
                         f"The grid covers {spans} (below the upper end), and the table's points run {found}. A "
                         "point outside the grid is refused, not dropped: the table does not annotate this array, "
                         "or its axis-0, axis-1, axis-2 are not voxel indices in z, y, x")
    at = at.astype(np.int64)
    flat = (at[:, 0] * grid.shape[1] + at[:, 1]) * grid.shape[2] + at[:, 2]
    order = np.argsort(flat, kind="stable")
    same = flat[order][1:] == flat[order][:-1]
    if value == "class":                        # two points of one class in a voxel paint the same thing
        same &= painted[order][1:] != painted[order][:-1]
    if same.any():
        n = int(np.flatnonzero(same)[0])
        a, b = int(order[n]), int(order[n + 1])
        raise ValueError(f"two points of {table.url} " + ("of different classes " if value == "class" else "")
                         + f"fall in one voxel, zyx {at[a].tolist()}: {row(a)} and {row(b)}; a voxel holds one "
                         "value, so one of them would be lost")
    top = int(painted.max()) if value == "class" and len(painted) else len(painted)
    if value == "class":
        dtype = np.dtype("uint8" if top <= 255 else "uint16" if top <= 65535 else "uint32")
    else:
        dtype = np.dtype("uint16" if top <= 65535 else "uint32")
    sz, sy, sx = grid.sizes or (1.0, 1.0, 1.0)
    return _Points(grid.shape, grid.voxel_nm, dtype, painted, at, radius, (sz / sx, sy / sx))
