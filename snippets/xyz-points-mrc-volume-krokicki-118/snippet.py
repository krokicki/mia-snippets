"""A label only: the points of one headerless text table (one point per line, three whitespace-separated numbers
`x y z`, as IMOD's model2point writes a model: `       46.12      284.94       64.30`) marked on the grid of the 3D
MRC tomogram they were picked in, as `zyx` instance ids.

`urls` are two files, in either order, told apart by their first bytes: the table and the MRC volume. Of the MRC
only the 1024-byte header is read, for the grid and the voxel size; never a voxel. `open_array` reads that header
and the whole table and checks every line. A point marks the voxel it lies in with its 1-based number in the file,
every other voxel is 0:

    column  x = floor(X - xy_first_voxel + 0.5)
    row     y = floor(Y - xy_first_voxel + 0.5)    from the first stored MRC row, or ny - 1 - that (y_origin: last_row)
    section z = floor(Z - z_first_section + 0.5)   from the first stored section, or nz - 1 - that (z_origin: last_section)

The coordinates have fractions, so where a whole number lies in a voxel matters, and the table says nothing: not
the coordinate of the centre of the first voxel in X and Y (`xy_first_voxel`: 0.5 when a whole number is a voxel's
edge, 0 or 1 when it is a voxel's centre, counted from 0 or 1), not that of the first section in Z
(`z_first_section`), nor which way Y and Z run against the stored rows and sections (`y_origin`, `z_origin`). The
four are required: the binding states them, on evidence. With `radius`, every voxel within that many voxels of a
point's voxel is marked too (a ball). `read` paints only the region it is asked for; nothing is kept between reads.
"""
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

FIRST = (0, 0.5, 1)                             # the coordinate of the centre of the first voxel, or section
Y_ORIGINS = ("first_row", "last_row")
Z_ORIGINS = ("first_section", "last_section")
MRC_MODES = (0, 1, 2, 6, 12)                    # the modes mrc-http-3 reads: this label pairs with what it opens
TABLE_MAX = 64 << 20                            # a point is 37 bytes; more than this is not a table of picks
Index = int | slice


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _is_text(head: bytes) -> bool:
    """Whether a file's first bytes are text, as a points table's are. An MRC header is binary integers: it has
    NULs."""
    return b"\0" not in head


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "volume the points are in and the other the x y z table")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); one of the two urls must be the MRC volume the points are in and "
                         "the other the x y z table")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _points(data: bytes, url: str) -> list[tuple[int, int, float, float, float]]:
    """(id, line number, X, Y, Z) of every point of the table, in file order. The id is the point's 1-based number
    among the file's points; blank lines are not points."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of points this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a table of points, three "
                         "numbers x y z on a line") from None
    points: list[tuple[int, int, float, float, float]] = []
    for line, raw in enumerate(text.split("\n"), 1):
        values = raw.split()
        if not values:
            continue
        xyz = [_number(v) for v in values]
        if len(values) != 3 or None in xyz:
            what = (f"{len(values)} values" if len(values) != 3 else "a value that is not a finite number")
            raise ValueError(f"{url} line {line}: {what}: {raw.strip()[:80]!r}; this snippet reads a table without "
                             "a header whose every line is three numbers, x y z, separated by white space (a table "
                             "with object, contour or value columns, a header or other separators is not read)")
        points.append((len(points) + 1, line, float(xyz[0]), float(xyz[1]), float(xyz[2])))
    return points


class _Points:
    """zyx instance ids: each point's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, z: np.ndarray,
                 y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume's: the points are in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        self._ids, self._z, self._y, self._x, self._radius = ids, z, y, x, radius   # in file order: ids ascend
        self.n_points = len(ids)

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of section k. A voxel in reach of several points takes
        the nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone, so
        a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's point
        for i in near.tolist():                                          # ids ascend: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this section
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


def _choice(params: dict, key: str, choices: tuple, what: str) -> object:
    value = params.get(key)
    if isinstance(value, bool) or value not in choices:
        raise ValueError(f"params.{key} must be one of {list(choices)} ({what}), got {value!r}; the table does not "
                         "say, so the binding states it with its evidence")
    return value


def open_array(src: Source, io: IO) -> Array:
    xy_first = float(_choice(
        src.params, "xy_first_voxel", FIRST,
        "the X and Y coordinate of the centre of the volume's first voxel: 0.5 when a whole number is a voxel's "
        "edge, as in IMOD model coordinates; 0 or 1 when it is a voxel's centre, counted from 0 or from 1"))
    z_first = float(_choice(
        src.params, "z_first_section", FIRST,
        "the Z coordinate of the centre of the volume's first section: 0 or 1 when a whole number is a section's "
        "centre, counted from 0, as in IMOD model coordinates, or from 1; 0.5 when it is a section's edge"))
    y_origin = _choice(src.params, "y_origin", Y_ORIGINS,
                       "whether Y counts from the first row the MRC stores or from its last")
    z_origin = _choice(src.params, "z_origin", Z_ORIGINS,
                       "whether Z counts from the first section the MRC stores or from its last")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the x y z table and the MRC volume whose voxels its "
                         f"coordinates are in, got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_text(h)]
    volumes = [(url, h) for url, h in heads if not _is_text(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as text; exactly one must, the x y z table, and the "
                         "other must be the MRC volume the points are in: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    table, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)
    points = _points(_head(io, table, TABLE_MAX + 1), table)
    # The voxel a point lies in: voxel k of an axis holds the coordinates first - 0.5 + k up to first + 0.5 + k.
    at = []
    for k, line, px, py, pz in points:
        i, j, s = (math.floor(px + (0.5 - xy_first)), math.floor(py + (0.5 - xy_first)),
                   math.floor(pz + (0.5 - z_first)))
        at.append((k, line, nz - 1 - s if z_origin == "last_section" else s,
                   ny - 1 - j if y_origin == "last_row" else j, i, (px, py, pz)))
    outside = [p for p in at if not (0 <= p[2] < nz and 0 <= p[3] < ny and 0 <= p[4] < nx)]
    if outside:
        k, line, _, _, _, (px, py, pz) = outside[0]
        lo, hi = xy_first - 0.5, z_first - 0.5
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}, the first point {k} on line {line}: X {px:g}, Y {py:g}, "
                         f"Z {pz:g}; with xy_first_voxel {xy_first:g} and z_first_section {z_first:g} this volume "
                         f"holds X from {lo:g} to below {lo + nx:g}, Y from {lo:g} to below {lo + ny:g} and Z from "
                         f"{hi:g} to below {hi + nz:g}. The table is not in voxels of this volume (bind the "
                         "tomogram it was picked in, at the same binning), or these two params are wrong")
    return _Points((nz, ny, nx), voxel, np.array([p[0] for p in at], np.int64), np.array([p[2] for p in at], np.int64),
                   np.array([p[3] for p in at], np.int64), np.array([p[4] for p in at], np.int64), radius)
