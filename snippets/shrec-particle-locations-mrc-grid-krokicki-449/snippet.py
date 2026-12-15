"""A label only: the particles of one SHREC Cryo-ET `particle_locations.txt` marked on the grid of an MRC volume of
the same tomogram, as `zyx` instance ids.

The table is text without a header, one particle per line, fields separated by spaces or tabs:

    class X Y Z rotation_Z1 rotation_X rotation_Z2          vesicle 62 288 177 NaN NaN NaN
                                                            3D2F 124 112 309 79.4005 216.2242 35.9804

`class` is a name (a PDB id, `vesicle`, `fiducial`), X Y Z are voxel indices of the tomogram and the three rotations
are angles or NaN. The rotations are checked and not used, and a row may end after Z (the four columns in which the
dataset's `misc/eval.py` takes results).

`urls` are two files, in either order, told apart by their first bytes: the table (text) and an MRC volume of the
tomogram. Of the MRC only the 1024-byte header is read, for the grid and the voxel size; never a voxel. `open_array`
reads that header and the whole table and checks every row. A particle marks one voxel with its 1-based row number,
which is its id in the tomogram's `occupancy_mask.mrc`; every other voxel is 0:

    column  x = floor(X + 0.5)
    row     y = floor(Y + 0.5)      rows and sections as the MRC stores them
    section z = floor(Z + 0.5)

The coordinates are array indices from 0, as the dataset's own `misc/eval.py` uses them
(`occupancy_mask[p_z, p_y, p_x]` on the array mrcfile returns), so no param states a frame. `classes` keeps the rows
of the classes it names; with `radius`, every voxel within that many voxels of a particle's voxel is marked too (a
ball). `read` paints only the region it is asked for; nothing is kept between reads.
"""
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MRC_MODES = (0, 1, 2, 3, 4, 6, 12, 101)     # every MRC2014 mode: only the header's nx, ny, nz and cell are used
MRC_ORDERS = ((1, 2, 3), (0, 0, 0))         # x fastest; 0 0 0 is a header that sets no order, read the same way
TABLE_MAX = 64 << 20                        # a row is 25 to 45 bytes; more than this is not one tomogram's table
RADIUS_MAX = 512
EXPECTED = ("this snippet reads a text table without a header, one particle per line as 'class X Y Z' or "
            "'class X Y Z rotation_Z1 rotation_X rotation_Z2' separated by spaces or tabs: a class name, three "
            "finite numbers, and three rotations that are numbers or NaN")
Index = int | slice
Row = tuple[int, int, str, float, float, float]     # id, line number, class, X, Y, Z


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a deflated zip member, a server without Range: the whole file is staged
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _is_text(head: bytes) -> bool:
    """Whether a file's first bytes are text, as the table's are. An MRC header is binary integers: it has NULs."""
    return b"\0" not in head


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header."""
    two = "one of the two urls must be an MRC volume of the tomogram and the other the table of its particles"
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; {two}")
    orders = "><" if h[212] == 0x11 else "<>"                   # MACHST: 0x44 little, 0x11 big; else what reads
    for order in orders:
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        if mode in MRC_MODES and min(nx, ny, nz) >= 1:
            break
    else:
        nx, ny, nz, mode = struct.unpack_from("<4i", h, 0)
        raise ValueError(f"{url}: not an MRC header (nx, ny, nz = {nx}, {ny}, {nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); {two}")
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if maps not in MRC_ORDERS:
        raise ValueError(f"{url}: axis order mapc/mapr/maps = {maps}; this snippet reads 1 2 3 (x fastest, z "
                         "slowest) and 0 0 0 (unset, read the same way), the orders in which the columns are x, "
                         "the rows y and the sections z")
    # cell is in Å over m samples (MRC2014); n stands in for an m that is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = None
    if all(math.isfinite(c) and c > 0 for c in cell):
        voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)}
    return (nz, ny, nx), voxel


def _number(text: str, nan: bool = False) -> float | None:
    """A field as a number: None when it is not one, or not a finite one (NaN passes when `nan`)."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) or (nan and math.isnan(value)) else None


def _rows(data: bytes, url: str) -> list[Row]:
    """Every row of the table, in file order. The id is the row's 1-based number among the table's rows; blank
    lines are not rows."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not the particle table of one tomogram; {EXPECTED}")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
    rows: list[Row] = []
    for number, line in enumerate(text.split("\n"), 1):
        fields = line.split()
        if not fields:
            continue
        found = None
        if len(fields) not in (4, 7):
            found = f"it has {len(fields)} fields, not 4 or 7"
        elif None in (xyz := [_number(v) for v in fields[1:4]]):
            found = "its X Y Z (fields 2 to 4) are not all finite numbers"
        elif None in [_number(v, nan=True) for v in fields[4:]]:
            found = "its rotations (fields 5 to 7) are not all numbers or NaN"
        if found:
            raise ValueError(f"{url} line {number}: {line.strip()[:80]!r}: {found}; {EXPECTED}")
        rows.append((len(rows) + 1, number, fields[0], float(xyz[0]), float(xyz[1]), float(xyz[2])))
    return rows


def _offered(rows: list[Row]) -> str:
    """The classes of a table with the number of rows of each, as an error lists them."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row[2]] = counts.get(row[2], 0) + 1
    return ", ".join(f"{name} ({n})" for name, n in sorted(counts.items())) or "none: the table has no rows"


class _Points:
    """zyx instance ids: each particle's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, dtype: np.dtype, ids: np.ndarray,
                 z: np.ndarray, y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume header's: the particles are in its voxels
        self.dtype: np.dtype = dtype
        self._ids, self._z, self._y, self._x, self._radius = ids, z, y, x, radius   # in file order: ids ascend
        self.n_points = len(ids)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of section k. A voxel in reach of several particles takes
        the nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone, so
        a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        if r == 0:
            near = near[::-1]       # of two particles in one voxel the later assignment stays: the lower id
            out[self._y[near] - y0, self._x[near] - x0] = self._ids[near]
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's particle
        for i in near.tolist():                                          # ids ascend: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this section
            ya, yb = max(yc - reach, y0), min(yc + reach + 1, y1)
            xa, xb = max(xc - reach, x0), min(xc + reach + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            window = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[window])
            best[window][take] = d[take]
            out[window][take] = self._ids[i]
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


def _wanted(params: dict, rows: list[Row], table: str) -> set[str] | None:
    """The class names params.classes keeps, or None for every row."""
    classes = params.get("classes")
    if classes is None:
        return None
    names = [classes] if isinstance(classes, str) else classes
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise ValueError(f"params.classes must be a class name or a list of class names, got {classes!r}; the "
                         f"classes of {table} (rows of each): {_offered(rows)}")
    missing = sorted(set(names) - {row[2] for row in rows})
    if missing:
        raise ValueError(f"params.classes names {missing}, which {table} does not have (names are compared as "
                         f"written); its classes (rows of each): {_offered(rows)}")
    return set(names)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, a particle_locations.txt table and an MRC volume of its "
                         f"tomogram (the grid its coordinates index), got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_text(h)]
    volumes = [(url, h) for url, h in heads if not _is_text(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as text; exactly one must, the table of particles, "
                         "and the other must be an MRC volume of the tomogram: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    table, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)
    rows = _rows(_head(io, table, TABLE_MAX + 1), table)
    wanted = _wanted(src.params, rows, table)
    # A whole number names a voxel, so a coordinate with a fraction goes to the nearest one (.5 goes up).
    at = [(k, line, name, math.floor(pz + 0.5), math.floor(py + 0.5), math.floor(px + 0.5), (px, py, pz))
          for k, line, name, px, py, pz in rows]
    outside = [p for p in at if not (0 <= p[3] < nz and 0 <= p[4] < ny and 0 <= p[5] < nx)]
    if outside:
        k, line, name, _, _, _, (px, py, pz) = outside[0]
        low = [min(p[6][a] for p in at) for a in range(3)]
        high = [max(p[6][a] for p in at) for a in range(3)]
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} particles lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}, the first row {k} on line {line}: {name} x {px:g}, "
                         f"y {py:g}, z {pz:g}; the coordinates are indices from 0, so this volume's run from 0 to "
                         f"{nx - 1}, {ny - 1} and {nz - 1}, and the table's run x {low[0]:g} to {high[0]:g}, "
                         f"y {low[1]:g} to {high[1]:g}, z {low[2]:g} to {high[2]:g}. The table is not in voxels of "
                         "this volume: bind a volume of the same tomogram on the grid the table was written for")
    kept = [p for p in at if wanted is None or p[2] in wanted]
    dtype = np.dtype("uint16" if len(rows) <= 65535 else "uint32")      # by the table, whatever classes are kept
    return _Points((nz, ny, nx), voxel, dtype, np.array([p[0] for p in kept], np.int64),
                   np.array([p[3] for p in kept], np.int64), np.array([p[4] for p in kept], np.int64),
                   np.array([p[5] for p in kept], np.int64), radius)
