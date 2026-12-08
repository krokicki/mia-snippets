"""A label only: the particles of one STAR table (RELION's text format: `data_` blocks, `loop_`, `_rln... #n` column
lines, one whitespace-separated row per particle) marked on the grid of the 3D MRC tomogram they were picked in, as
`zyx` instance ids.

`urls` are two files, in either order, told apart by their first bytes: the STAR table and the MRC volume. Of the
MRC only the 1024-byte header is read, for the grid and the voxel size; never a voxel. `open_array` reads that
header and the whole table and checks every row. The columns `_rlnCoordinateX`, `_rlnCoordinateY` and
`_rlnCoordinateZ` are taken by name. A particle marks one voxel with its 1-based row number, every other voxel is 0:

    column  x = floor(X + 0.5) - first_voxel
    row     y = floor(Y + 0.5) - first_voxel   from the first stored MRC row, or ny - 1 - that (y_origin: last_row)
    section z = floor(Z + 0.5) - first_voxel   from the first stored section, or nz - 1 - that (z_origin: last_section)

A STAR table does not say whether its first voxel is 0 or 1, nor which way Y and Z run against the stored rows and
sections, so `first_voxel`, `y_origin` and `z_origin` are required: the binding states them, on evidence. With
`radius`, every voxel within that many voxels of a particle's voxel is marked too (a ball). `read` paints only the
region it is asked for; nothing is kept between reads.
"""
import math
import re
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COORDS = ("_rlnCoordinateX", "_rlnCoordinateY", "_rlnCoordinateZ")
NAMES = ("_rlnTomoName", "_rlnMicrographName")  # the column that says which tomogram a row belongs to, if any
FIRST_VOXELS = (0, 1)
Y_ORIGINS = ("first_row", "last_row")
Z_ORIGINS = ("first_section", "last_section")
MRC_MODES = (0, 1, 2, 6, 12)                    # the modes mrc-http-3 reads: this label pairs with what it opens
TABLE_MAX = 256 << 20                           # a table is about 150 bytes a particle; more than this is not one
SHOWN = 20                                      # entries listed in an error at most
TOKEN = re.compile(r"'[^']*'|\"[^\"]*\"|\S+")   # a STAR value: quoted, or a run without white space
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
    """Whether a file's first bytes are text, as a STAR table's are. An MRC header is binary integers: it has NULs."""
    return b"\0" not in head


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "volume the particles are in and the other the STAR table")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                         f"{list(MRC_MODES)}); one of the two urls must be the MRC volume the particles are in and "
                         "the other the STAR table")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


class _Loop:
    """One `loop_` of a STAR file: its data block, its column names and its rows as (line number, text)."""

    def __init__(self, block: str | None, line: int) -> None:
        self.block, self.line = block, line
        self.columns: list[str] = []
        self.rows: list[tuple[int, str]] = []
        self.open = True            # still taking column lines

    def describe(self) -> str:
        block = "no data_ block" if self.block is None else f"data_{self.block}"
        columns = ", ".join(self.columns[:SHOWN]) + (", ..." if len(self.columns) > SHOWN else "")
        return f"{block} loop_ on line {self.line} ({len(self.rows)} rows; columns {columns or 'none'})"


def _loops(data: bytes, url: str) -> list[_Loop]:
    """Every loop_ of a STAR file. `#` lines are comments, blank lines nothing; a `_name value` pair outside a loop's
    column lines is a block's single value and ends the loop before it."""
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a particle table this snippet reads")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a STAR table (data_, loop_, "
                         "_rln... column lines, one row per particle)") from None
    loops: list[_Loop] = []
    block: str | None = None
    loop: _Loop | None = None
    for number, raw in enumerate(text.split("\n"), 1):
        row = raw.strip()
        if not row or row.startswith("#"):
            continue
        if row.startswith("data_"):
            block, loop = row[5:], None
        elif row == "loop_":
            loop = _Loop(block, number)
            loops.append(loop)
        elif row.startswith("_"):
            if loop is not None and loop.open:
                loop.columns.append(row.split()[0])
            else:
                loop = None                 # a single value of the block
        elif loop is not None and loop.columns:
            loop.open = False
            loop.rows.append((number, row))
        else:
            raise ValueError(f"{url} line {number}: {row[:80]!r} is outside any loop_; this snippet reads a STAR "
                             "table (data_, loop_, _rln... column lines, one row per particle)")
    return loops


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _particles(data: bytes, url: str, tomogram: str | None) -> list[tuple[int, int, float, float, float]]:
    """(id, line number, X, Y, Z) of every particle of the table's one coordinate loop, in file order. The id is the
    row's 1-based number in the loop, whether or not `tomogram` leaves rows out."""
    loops = _loops(data, url)
    having = [lp for lp in loops if all(c in lp.columns for c in COORDS)]
    if len(having) != 1:
        found = "; ".join(lp.describe() for lp in loops[:SHOWN]) or "no loop_ at all"
        raise ValueError(f"{url}: {len(having)} of its loops have the columns {', '.join(COORDS)}, and this snippet "
                         f"reads a table with exactly one. The file has: {found}")
    loop = having[0]
    twice = sorted({c for c in loop.columns if loop.columns.count(c) > 1})
    if twice:
        raise ValueError(f"{url}: {loop.describe()} names a column twice: {', '.join(twice[:SHOWN])}")
    at = [loop.columns.index(c) for c in COORDS]
    name_column = next((c for c in NAMES if c in loop.columns), None)
    named = loop.columns.index(name_column) if name_column else None
    rows: list[tuple[int, int, float, float, float, str | None]] = []
    counts: dict[str, int] = {}
    for k, (line, row) in enumerate(loop.rows, 1):
        values = TOKEN.findall(row)
        if len(values) != len(loop.columns):
            raise ValueError(f"{url} line {line}: {len(values)} values for the loop's {len(loop.columns)} columns: "
                             f"{row[:120]!r}")
        xyz = [_number(values[i]) for i in at]
        if None in xyz:
            raise ValueError(f"{url} line {line}: {', '.join(COORDS)} are not three finite numbers: "
                             f"{[values[i][:30] for i in at]}")
        name = values[named].strip("'\"") if named is not None else None
        if name is not None:
            counts[name] = counts.get(name, 0) + 1
        rows.append((k, line, float(xyz[0]), float(xyz[1]), float(xyz[2]), name))
    offered = ", ".join(f"{n!r} ({c} rows)" for n, c in list(counts.items())[:SHOWN]) + (
        f", ... ({len(counts)} names)" if len(counts) > SHOWN else "")
    if tomogram is not None:
        if name_column is None:
            raise ValueError(f"params.tomogram is {tomogram!r} but {url} has no column that names a tomogram "
                             f"({' or '.join(NAMES)}); remove the param. Its columns: {', '.join(loop.columns[:SHOWN])}")
        if tomogram not in counts:
            raise ValueError(f"params.tomogram {tomogram!r} is not a value of {name_column} in {url}; the table has "
                             f"{offered or 'no rows'}")
        rows = [r for r in rows if r[5] == tomogram]
    elif len(counts) > 1:
        raise ValueError(f"{url}: its rows are of {len(counts)} tomograms ({name_column}); set params.tomogram to the "
                         f"one whose volume is bound: {offered}")
    return [r[:5] for r in rows]


class _Points:
    """zyx instance ids: each particle's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, z: np.ndarray,
                 y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume's: the particles are in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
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
    first = _choice(src.params, "first_voxel", FIRST_VOXELS,
                    "the coordinate of the volume's first voxel: 0 when the table counts voxels from 0, 1 when from 1")
    y_origin = _choice(src.params, "y_origin", Y_ORIGINS,
                       "whether Y counts from the first row the MRC stores or from its last")
    z_origin = _choice(src.params, "z_origin", Z_ORIGINS,
                       "whether Z counts from the first section the MRC stores or from its last")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    tomogram = src.params.get("tomogram")
    if tomogram is not None and not isinstance(tomogram, str):
        raise ValueError(f"params.tomogram must be a name as the table writes it (text), got {tomogram!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the STAR table and the MRC volume whose voxels its "
                         f"coordinates are in, got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_text(h)]
    volumes = [(url, h) for url, h in heads if not _is_text(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as text; exactly one must, the STAR table, and the "
                         "other must be the MRC volume the particles are in: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    table, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)
    particles = _particles(_head(io, table, TABLE_MAX + 1), table, tomogram)
    # A whole number names a voxel (every tool that writes these columns counts voxels, from 0 or from 1), so a
    # coordinate with a fraction goes to the nearest one.
    at = []
    for k, line, px, py, pz in particles:
        i, j, s = (math.floor(v + 0.5) - int(first) for v in (px, py, pz))
        at.append((k, line, nz - 1 - s if z_origin == "last_section" else s,
                   ny - 1 - j if y_origin == "last_row" else j, i, (px, py, pz)))
    outside = [p for p in at if not (0 <= p[2] < nz and 0 <= p[3] < ny and 0 <= p[4] < nx)]
    if outside:
        k, line, _, _, _, (px, py, pz) = outside[0]
        last = [n - 1 + int(first) for n in (nx, ny, nz)]
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} particles lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}, the first row {k} on line {line}: X {px:g}, Y {py:g}, "
                         f"Z {pz:g}; with first_voxel {first} the coordinates of this volume run from {first} to "
                         f"{last[0]}, {last[1]} and {last[2]}. The table is not in voxels of this volume (bind the "
                         "tomogram it was picked in, at the same binning), or first_voxel is wrong")
    return _Points((nz, ny, nx), voxel, np.array([p[0] for p in at], np.int64), np.array([p[2] for p in at], np.int64),
                   np.array([p[3] for p in at], np.int64), np.array([p[4] for p in at], np.int64), radius)
