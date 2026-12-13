"""The rows of one tomogram of an EM motive list, as a label on that tomogram's grid.

Two urls, in either order: an EM motive list (a 20 x N float table, one row of 20 values per point, as TOM, AV3
and subTOM write it) that holds the points of many tomograms at once, and the MRC volume of one of them. The param
`tomogram` names the tomogram by its number in column 5 of the list; only its rows are painted. The label has the
volume's shape, 0 background, and at the voxel of each kept row (columns 8-10 = x, y, z counted from 1, with the
shifts of columns 11-13 added when `shifts` is true), or in a ball of `radius` voxels around it, the row's number
in the list, its feature index (column 6) or its class (column 20), as `ids` says. Of the volume only the header
is read.
"""
import math
import re
import struct
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "em-motl-tomogram-mrc-grid-krokicki-260"
MRC_BYTES = {0: 1, 1: 2, 2: 4, 6: 2, 12: 2}         # MRC2014 mode -> bytes per voxel
EM_HEADER = 512
EM_ORDER = {6: "<", 0: ">", 3: ">", 5: ">"}         # EM machine code (byte 0) -> byte order: PC; OS-9, SGI, Mac
EM_FLOATS = {5: "f4", 9: "f8"}                      # EM data type code (byte 3) of a table of floats
COLUMNS = 20                                        # values per row of a motive list
MOTL_MAX = 256 << 20                                # bytes; a motive list is 80 bytes a row
# Columns, counted from 0 (the README and the errors count them from 1, as the format's documents do).
DATASET, NUMBER, TOMOGRAM, FEATURE, CLASS = 1, 2, 4, 5, 19
XYZ, SHIFTS = (7, 8, 9), (10, 11, 12)
IDS = {"particle": None, "feature": FEATURE, "class": CLASS}
Index = int | slice


def _open(io: IO, url: str) -> BinaryIO:
    """The file by range, or a copy staged whole when it is a deflated zip member."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _head(fh: BinaryIO) -> tuple[bytes, int]:
    size = fh.seek(0, 2)
    fh.seek(0)
    return fh.read(1024), size


def _motl(h: bytes, size: int) -> tuple[np.dtype, int] | str:
    """(stored dtype, rows) of an EM motive list, or why the file is not one. EM header: byte 0 the machine,
    byte 3 the data type, three int32 sizes at byte 4, the values after 512 bytes, x fastest."""
    if len(h) < EM_HEADER or h[0] not in EM_ORDER or h[3] not in EM_FLOATS:
        return (f"not an EM file of floats (its first 4 bytes are {list(h[:4])}; a motive list starts with a "
                f"machine code of {sorted(EM_ORDER)}, 0, 0 and a type of {sorted(EM_FLOATS)})")
    stored = np.dtype(EM_ORDER[h[0]] + EM_FLOATS[h[3]])
    nx, ny, nz = struct.unpack_from(EM_ORDER[h[0]] + "3i", h, 4)
    if nx != COLUMNS or nz != 1 or ny < 1:
        return f"an EM file of {nx} x {ny} x {nz} {stored.name}, not the {COLUMNS} x N x 1 of a motive list"
    if size < EM_HEADER + COLUMNS * ny * stored.itemsize:
        return f"an EM motive list of {ny} rows cut short: {size} bytes"
    return stored, ny


def _grid(h: bytes, size: int) -> tuple[tuple[int, int, int], dict[str, float] | None] | str:
    """((nz, ny, nx), voxel size in nm) of an MRC volume as mrc-http-3 reads it, or why the file is not one."""
    if len(h) < 1024:
        return f"{len(h)} bytes, too short for an MRC header"
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    (nsymbt,) = struct.unpack_from(order + "i", h, 92)
    if min(nx, ny, nz) < 1 or nsymbt < 0 or mode not in MRC_BYTES:
        return f"not an MRC volume this snippet reads (nx, ny, nz = {nx}, {ny}, {nz}, mode {mode}, nsymbt {nsymbt})"
    if size < 1024 + nsymbt + nx * ny * nz * MRC_BYTES[mode]:
        return f"an MRC header of {nx} x {ny} x {nz} voxels of mode {mode} on a file of only {size} bytes"
    if maps != (1, 2, 3):
        return f"an MRC volume with the axis order mapc/mapr/maps = {maps}; only 1 2 3 is read"
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]     # cell is in Å over m samples
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _what(motl: tuple[np.dtype, int] | str, grid: tuple[tuple[int, int, int], dict[str, float] | None] | str) -> str:
    if not isinstance(motl, str):
        return f"an EM motive list of {motl[1]} rows"
    if not isinstance(grid, str):
        nz, ny, nx = grid[0]
        return f"an MRC volume of {nx} x {ny} x {nz} voxels (x, y, z)"
    return f"neither: {motl}; {grid}"


def _counts(values: np.ndarray) -> str:
    """`1: 1206, 2: 2154`: the distinct values of a column and their rows."""
    u, c = np.unique(values, return_counts=True)
    shown = ", ".join(f"{v:g}: {k}" for v, k in zip(u[:12].tolist(), c[:12].tolist()))
    return shown + (f", ... ({len(u)} values)" if len(u) > 12 else "")


def _offers(table: np.ndarray) -> str:
    """What the list holds, a line per tomogram number: its rows, what columns 2 and 3 say of them, and the
    values of the feature and class columns."""
    lines = []
    for tom in np.unique(table[:, TOMOGRAM]).tolist():
        rows = table[table[:, TOMOGRAM] == tom]
        lines.append(f"{tom:g}: {len(rows)} rows (column 2: {_counts(rows[:, DATASET])}; column 3: "
                     f"{_counts(rows[:, NUMBER])}; feature, column 6: {_counts(rows[:, FEATURE])}; class, column "
                     f"20: {_counts(rows[:, CLASS])})")
    return "; ".join(lines)


def _whole(value: object, what: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"params.{what} must be a whole number >= {least}, got {value!r}")
    return value


def _voxels(rows: np.ndarray, shifts: bool) -> np.ndarray:
    """The 0-based voxel (x, y, z) of each row: positions count from 1 (a motive list is a MATLAB table), so
    position p is voxel p - 1, the nearest for a fractional p. NaN and infinity become a voxel outside any grid."""
    pos = rows[:, XYZ] + (rows[:, SHIFTS] if shifts else 0.0)
    pos = np.where(np.isfinite(pos), np.clip(pos, -1e9, 1e9), -1e9)
    return np.floor(pos + 0.5).astype(np.int64) - 1


def _inside(at: np.ndarray, shape: tuple[int, int, int]) -> np.ndarray:
    nz, ny, nx = shape
    return ((at >= 0) & (at < (nx, ny, nz))).all(axis=1)


class _Marks:
    """zyx ids: each kept row's id at its voxel, or in a ball around it; else 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the list is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, at: np.ndarray,
                 ids: np.ndarray, dtype: np.dtype, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the volume's: the positions are in its voxels
        self.dtype: np.dtype = dtype
        self._x, self._y, self._z = at[:, 0].copy(), at[:, 1].copy(), at[:, 2].copy()
        self._ids, self._radius = ids, radius

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several rows takes the
        nearest, measured between voxels, and the earlier row of two equally near: each voxel is decided alone,
        so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's row
        for i in near.tolist():                                          # in file order: the earlier row first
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


def _select(table: np.ndarray, url: str, params: dict) -> tuple[np.ndarray, np.ndarray]:
    """(row indices kept, the rows of the tomogram before `feature` and `class` are applied)."""
    if not (np.isfinite(table[:, TOMOGRAM]).all() and (table[:, TOMOGRAM] == np.round(table[:, TOMOGRAM])).all()):
        raise ValueError(f"{url}: column 5 does not hold whole tomogram numbers in every row "
                         f"({_counts(table[:, TOMOGRAM])}), so this list cannot be split by tomogram")
    tomogram = params.get("tomogram")
    if tomogram is None:
        raise ValueError(f"params.tomogram is required: the tomogram number (column 5) whose rows are the label of "
                         f"the bound volume. {url} holds {len(table)} rows of these tomogram numbers: "
                         f"{_offers(table)}")
    tomogram = _whole(tomogram, "tomogram", 0)
    of = table[:, TOMOGRAM] == tomogram
    if not of.any():
        raise ValueError(f"params.tomogram {tomogram} is not a tomogram number (column 5) of {url}, which holds "
                         f"these: {_offers(table)}")
    keep = of.copy()
    for key, column, n in (("feature", FEATURE, 6), ("class", CLASS, 20)):
        value = params.get(key)
        if value is None:
            continue
        value = _whole(value, key, 0)
        keep &= table[:, column] == value
        if not keep.any():
            raise ValueError(f"params.{key} {value}: no row of tomogram {tomogram} in {url} has it in column {n}"
                             f"{' together with the other params' if (of & (table[:, column] == value)).any() else ''}"
                             f"; the tomogram's rows hold feature (column 6) {_counts(table[of, FEATURE])} and "
                             f"class (column 20) {_counts(table[of, CLASS])}")
    return np.flatnonzero(keep), table[of]


def _named(table: np.ndarray, of: np.ndarray, url: str, volume: str, tomogram: int) -> None:
    """Refuses a volume whose file name states another tomogram than the rows do. It applies to names of the
    form D<dataset>_TS_<tomogram> (EMPIAR-12795: D01_TS_06_aligned.rec), whose two numbers the list repeats in
    columns 2 and 3 of every row; any other name, or rows that do not agree among themselves, pass unchecked."""
    name = re.search(r"D(\d+)_TS_(\d+)[^/]*$", volume.split("::")[-1])
    stated = np.unique(of[:, (DATASET, NUMBER)], axis=0)
    if name is None or len(stated) != 1:
        return
    want = (int(name.group(1)), int(name.group(2)))
    if tuple(stated[0].tolist()) == want:
        return
    match = np.unique(table[(table[:, DATASET] == want[0]) & (table[:, NUMBER] == want[1]), TOMOGRAM])
    raise ValueError(
        f"{url}: the rows of tomogram {tomogram} state dataset {stated[0][0]:g}, tomogram {stated[0][1]:g} (columns "
        f"2 and 3), and the bound volume is named for dataset {want[0]}, tomogram {want[1]}: {volume}. "
        + (f"The rows of that volume are tomogram {', '.join(f'{t:g}' for t in match.tolist())}: set params.tomogram to it"
           if match.size else
           f"No row of the list states dataset {want[0]}, tomogram {want[1]}: the list holds no points of this "
           f"volume, which has no label here. The list holds: {_offers(table)}"))


def _ids(table: np.ndarray, kept: np.ndarray, which: str, url: str) -> tuple[np.ndarray, np.dtype]:
    """The id of each kept row and the label's dtype, which is the same for every tomogram of one list."""
    column = IDS[which]
    if column is None:
        ids, top = kept + 1, len(table)                 # the row's number in the list, from 1
    else:
        values = table[kept, column]
        if not (np.isfinite(values).all() and (values == np.round(values)).all() and (values >= 1).all()):
            raise ValueError(f"params.ids {which}: column {column + 1} of the kept rows of {url} does not hold whole "
                             f"numbers >= 1 ({_counts(values)}); 0 is the background")
        ids = values.astype(np.int64)
        whole = table[:, column]
        top = int(max(ids.max(), whole[np.isfinite(whole)].max()))
    if top > np.iinfo(np.uint32).max:
        raise ValueError(f"params.ids {which}: ids up to {top} do not fit a uint32 label")
    dtype = np.dtype("uint8" if top <= 255 else "uint16" if top <= 65535 else "uint32")
    return ids.astype(dtype), dtype


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 2:
        raise ValueError(f"{NAME} reads two urls, an EM motive list and the MRC volume of one of its tomograms, got "
                         f"{len(src.urls)}")
    which = params.get("ids", "particle")
    if which not in IDS:
        raise ValueError(f"params.ids must be one of {', '.join(IDS)} (absent: particle), got {which!r}")
    shifts = params.get("shifts", False)
    if not isinstance(shifts, bool):
        raise ValueError(f"params.shifts must be true or false (absent: false), got {shifts!r}")
    radius = _whole(params.get("radius", 0), "radius", 0)

    files = [(url, _open(io, url)) for url in src.urls]
    try:
        found = [(url, fh, _motl(*head), _grid(*head)) for url, fh, head in ((u, f, _head(f)) for u, f in files)]
        lists = [(url, fh, m) for url, fh, m, _ in found if not isinstance(m, str)]
        grids = [(url, g) for url, _, _, g in found if not isinstance(g, str)]
        if len(lists) != 1 or len(grids) != 1:
            raise ValueError("the two urls must be one EM motive list (20 float columns, one plane) and one MRC "
                             "volume: " + "; ".join(f"{url} is {_what(m, g)}" for url, _, m, g in found))
        (url, fh, (stored, n)), (volume, (shape, voxel)) = lists[0], grids[0]
        if n * COLUMNS * stored.itemsize > MOTL_MAX:
            raise ValueError(f"{url}: {n} rows, more than a motive list of {MOTL_MAX} bytes")
        fh.seek(EM_HEADER)
        data = fh.read(n * COLUMNS * stored.itemsize)
        if len(data) != n * COLUMNS * stored.itemsize:
            raise OSError(f"{url}: {len(data)} of the {n * COLUMNS * stored.itemsize} bytes of its {n} rows read")
    finally:
        for _, fh in files:
            fh.close()
    table = np.frombuffer(data, stored).reshape(n, COLUMNS).astype(np.float64)

    kept, of = _select(table, url, params)
    _named(table, of, url, volume, params["tomogram"])
    # The positions as picked (columns 8-10) must all be voxels of the volume: that is the check that the volume
    # is the rows' tomogram. A refined position (shifts added) may leave it by its shift; such a row marks only
    # the part of its ball that is inside.
    outside = ~_inside(_voxels(table[kept], False), shape)
    if outside.any():
        nz, ny, nx = shape
        pos = table[kept][:, XYZ]
        lo, hi = np.nanmin(pos, axis=0), np.nanmax(pos, axis=0)
        j = int(np.flatnonzero(outside)[0])
        fits = [f"{tom:g}" for tom in np.unique(table[:, TOMOGRAM]).tolist()
                if _inside(_voxels(table[table[:, TOMOGRAM] == tom], False), shape).all()]
        raise ValueError(
            f"{url}: {int(outside.sum())} of the {len(kept)} rows kept of tomogram {params['tomogram']} lie outside "
            f"the {nx} x {ny} x {nz} voxels (x, y, z) of {volume}, the first row {int(kept[j]) + 1} at x "
            f"{pos[j][0]:g}, y {pos[j][1]:g}, z {pos[j][2]:g} (columns 8-10, counted from 1); the kept rows span "
            f"x {lo[0]:g}..{hi[0]:g}, y {lo[1]:g}..{hi[1]:g}, z {lo[2]:g}..{hi[2]:g}; the rows outside have class "
            f"(column 20) {_counts(table[kept][outside][:, CLASS])}, of the tomogram's {_counts(of[:, CLASS])}. "
            f"Either this volume is not the tomogram these rows were picked in (tomogram numbers whose rows all "
            f"lie inside it: {', '.join(fits) if fits else 'none, the list has no tomogram that fits this volume'}), "
            f"or a few rows are not points of it (keep one class with params.class)")
    at = _voxels(table[kept], shifts)
    ids, dtype = _ids(table, kept, which, url)
    return _Marks(shape, voxel, at, ids, dtype, radius)
