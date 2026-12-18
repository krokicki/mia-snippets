"""A label only: the cell detections of a LightSuite points table (`cell_locations`, a MATLAB v7.3 file, which is
HDF5), marked on the grid of the downsampled TIFF stack beside it, as `zyx` instance ids.

`cell_locations_sample.mat` holds one row per detection, N x 6 in MATLAB and stored 6 x N:

    cell_locations          x, y, z, intensity, diameter_um, elongation      (single)
    cell_locations_columns  the six names, 'x_px' 'y_px' 'z_px' ...          (read when it is there)
    pixel_size_um           1.44, 1.44, 5: the voxel the x, y, z count in    (x, y, z)

x, y, z are positions in the voxels of the full-resolution stack, counted as MATLAB counts them (the centre of the
first voxel is 1), x along the columns, y along the rows and z along the pages. The stack is not in the deposit:
the volume to mark them on is its copy at `voxel_um` micrometres a voxel (`sample_register_20um.tif`), so

    index = floor((coordinate - 0.5) * pixel_size_um / voxel_um)         per axis, 0-based

`urls`, in any order, told apart by what the files hold: the points file, the TIFF whose grid the label takes (the
file the paired raw reads; only its header is used, never a page), and optionally `cell_labels.mat`, whose `igood`
says for each row whether the classifier called it a cell. With it `params.igood` keeps the rows of one call.

A marked voxel holds the row's number in the table, from 1 as MATLAB numbers rows; every other voxel is 0. Of
several rows that fall in one voxel the lowest row number is the one painted. With `radius`, every voxel within
that many voxels of a row's voxel is marked too. `read` paints only the region it is asked for.
"""
import math
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "lightsuite-cell-points-mat73-tiff-grid-i665"
POINTS, CALLS, SIZE, COLUMNS = "cell_locations", "igood", "pixel_size_um", "cell_locations_columns"
XYZ = ("x_px", "y_px", "z_px")      # what cell_locations_columns calls the three coordinates
RADIUS_MAX = 16
COLUMNS_MAX = 64            # a table of more columns than this is one stored rows first, not MATLAB's
ID_MAX = 2**32 - 1
LISTED = 30
TIFF_AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}      # tifffile letter -> zyx
URLS = (f"urls are, in any order: one MATLAB v7.3 file with the points table {POINTS!r} "
        "(<mouse>/cell_locations_sample.mat), the TIFF stack whose grid they are marked on (the file the paired raw "
        f"reads, <mouse>/sample_register_20um.tif), and optionally one MATLAB v7.3 file with {CALLS!r} "
        "(<mouse>/cell_labels.mat)")
Index = int | slice
File = BinaryIO | Path


def _file(io: IO, url: str) -> File:
    """The file by range where it can be read so, staged whole where not (a deflated zip member)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return io.fetch(url)


def _head(file: File) -> bytes:
    if isinstance(file, Path):
        with open(file, "rb") as fh:
            return fh.read(128)
    file.seek(0)
    head = file.read(128)
    file.seek(0)
    return head


def _kind(head: bytes) -> str:
    """What a file is by its first bytes: 'tiff', 'mat73' (HDF5, as MATLAB v7.3 writes it behind a 512-byte text
    header, or bare), 'mat5' (MATLAB v5 to v7, not HDF5) or 'other'."""
    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "tiff"
    if head[:8] == b"\x89HDF\r\n\x1a\n" or head[:10] == b"MATLAB 7.3":
        return "mat73"
    if head[:6] == b"MATLAB":
        return "mat5"
    return "other"


def _variables(f: h5py.File) -> str:
    """The file's variables, each with its dtype and stored shape, as an error names them."""
    rows = [f"{name} ({obj.dtype} {list(obj.shape)})" if isinstance(obj, h5py.Dataset) else f"{name} (a struct)"
            for name, obj in f.items() if not name.startswith("#")]     # '#refs#', '#subsystem#': MATLAB's own
    more = f", … ({len(rows)} in all)" if len(rows) > LISTED else ""
    return f"its variables (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _text(f: h5py.File, ref: object) -> str | None:
    """A MATLAB char array behind an HDF5 reference (a cell of a cell array), or None when it is not one."""
    try:
        ds = f[ref]
    except (TypeError, ValueError, KeyError):
        return None
    if not isinstance(ds, h5py.Dataset) or ds.dtype.kind not in "ui" or ds.size > 256:
        return None
    return "".join(chr(int(c)) for c in np.ravel(ds[()]))


class _Table:
    """The points file: for every row its x, y, z in micrometres from the corner of the stack, measured to the
    position inside the voxel, and the voxel they were counted in."""

    def __init__(self, f: h5py.File, url: str) -> None:
        ds = f.get(POINTS)
        if (not isinstance(ds, h5py.Dataset) or ds.dtype.kind not in "fiu" or ds.ndim != 2
                or not 3 <= ds.shape[0] <= COLUMNS_MAX):
            found = f"{POINTS!r} is {ds.dtype} {list(ds.shape)}" if isinstance(ds, h5py.Dataset) else \
                f"it has no {POINTS!r}"
            raise ValueError(f"{url}: {found}; this snippet reads {POINTS!r} as MATLAB v7.3 stores an N x C table "
                             f"of numbers, C x N with the columns x, y, z first (C from 3 to {COLUMNS_MAX}; a table "
                             f"stored N x C, rows first, is not read). The file holds {_variables(f)}")
        width, rows = (int(n) for n in ds.shape)
        if not 1 <= rows <= ID_MAX:
            raise ValueError(f"{url}: {POINTS!r} has {rows} rows (stored {list(ds.shape)}); a row is painted as its "
                             f"number, 1 to {ID_MAX}, so there is nothing to mark")
        names: list[str | None] | None = None
        cols = f.get(COLUMNS)
        if isinstance(cols, h5py.Dataset) and cols.dtype.kind == "O":
            names = [_text(f, ref) for ref in np.ravel(cols[()])]
        if names is None:
            at = (0, 1, 2)          # the dataset's README: columns [x y z intensity diameter_um elongation]
        elif len(names) == width and all(n in names for n in XYZ):
            at = tuple(names.index(n) for n in XYZ)
        else:
            raise ValueError(f"{url}: {COLUMNS!r} names the {len(names)} columns {names}, and {POINTS!r} has "
                             f"{width}; the coordinates are read from the columns named {', '.join(XYZ)}, which "
                             "this file does not have one each of")
        size = f.get(SIZE)
        px = [float(v) for v in np.ravel(size[()])] if isinstance(size, h5py.Dataset) and size.dtype.kind in "fiu" \
            and size.size == 3 else []
        if len(px) != 3 or not all(math.isfinite(v) and v > 0 for v in px):
            raise ValueError(f"{url}: no {SIZE!r} of three positive numbers (the x, y, z size in micrometres of the "
                             f"voxels that {POINTS!r} counts in); without it the points cannot be placed on another "
                             f"grid. The file holds {_variables(f)}")
        table = np.asarray(ds[()], np.float64)
        xyz = np.stack([table[c] for c in at], axis=1)                      # rows x (x, y, z), MATLAB voxel units
        if not np.isfinite(xyz).all():
            bad = np.flatnonzero(~np.isfinite(xyz).all(axis=1))
            raise ValueError(f"{url}: {bad.size} of the {rows} rows of {POINTS!r} have an x, y or z that is not a "
                             f"finite number, the first row {int(bad[0]) + 1}; such a row has no voxel")
        self.url, self.rows, self.pixel_um = url, rows, tuple(px)
        self.columns = names if names is not None else ["x", "y", "z", "…"]
        # MATLAB counts from 1 and a voxel's coordinate is its centre's, so voxel 1 spans 0.5 to 1.5
        self.zyx_um: np.ndarray = (xyz[:, ::-1] - 0.5) * np.array(px[::-1])
        self.stored = f"{ds.dtype} {list(ds.shape)}"

    def extent(self) -> str:
        lo, hi = self.zyx_um.min(axis=0), self.zyx_um.max(axis=0)
        return ", ".join(f"{a} {lo[k]:.1f} to {hi[k]:.1f}" for k, a in enumerate("zyx"))


def _calls(f: h5py.File, url: str, rows: int, points_url: str) -> np.ndarray:
    """`igood` of cell_labels.mat as one 0 or 1 per row of the points table."""
    ds = f.get(CALLS)
    if not isinstance(ds, h5py.Dataset) or ds.dtype.kind not in "biu":
        raise ValueError(f"{url}: no {CALLS!r} of whole numbers (the classifier's call per row of {POINTS!r}: 1 a "
                         f"cell, 0 not). The file holds {_variables(f)}")
    calls = np.ravel(ds[()])
    if calls.size != rows:
        raise ValueError(f"{url}: {CALLS!r} has {calls.size} values (stored {list(ds.shape)}) and {POINTS!r} of "
                         f"{points_url} has {rows} rows; the calls are per row, so the two files are not of one "
                         "sample. Bind the cell_labels.mat of the folder the points file is in")
    if ((calls != 0) & (calls != 1)).any():
        raise ValueError(f"{url}: {CALLS!r} holds values other than 0 and 1 "
                         f"({np.unique(calls)[:8].tolist()}); it is read as the classifier's yes or no per row")
    return calls.astype(np.uint8)


def _grid(tif: tifffile.TiffFile, url: str) -> tuple[int, int, int]:
    """The z, y, x shape of the TIFF's first series, with the axes of length 1 dropped as the readers of the raw
    drop them (tiff-zip-member and those after it): pages, rows, columns."""
    s = tif.series[0]
    kept = [(TIFF_AXIS.get(a, "?"), int(n)) for a, n in zip(s.axes, s.shape) if n > 1 or a in "YX"]
    if "".join(a for a, _ in kept) != "zyx":
        raise ValueError(f"{url}: the TIFF's first series is {tuple(s.shape)} with tifffile axes {s.axes!r}, not a "
                         "stack of grey pages (z, y, x); the points have an x, a y and a z, and are marked on such "
                         "a stack only")
    return kept[0][1], kept[1][1], kept[2][1]


def _ball(radius: int) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """The voxel offsets (dz, dy, dx) within `radius`, in groups of equal distance, the farthest group first."""
    d = np.arange(-radius, radius + 1)
    dz, dy, dx = (v.ravel() for v in np.meshgrid(d, d, d, indexing="ij"))
    d2 = dz * dz + dy * dy + dx * dx
    return [(dz[d2 == v], dy[d2 == v], dx[d2 == v]) for v in np.unique(d2[d2 <= radius * radius])[::-1].tolist()]


class _Points:
    """zyx instance ids: each kept row's number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None       # no file states the grid's: the TIFF has no resolution tags

    def __init__(self, shape: tuple[int, int, int], rows: np.ndarray, at: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype("uint32")
        flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
        order = np.lexsort((rows, flat))                    # by voxel, z first, and by row number inside a voxel
        first = np.ones(order.size, bool)
        first[1:] = flat[order][1:] != flat[order][:-1]     # the lowest row number of each voxel
        order = order[first]
        self._ids = rows[order].astype(np.uint32)
        self._y, self._x = at[order, 1], at[order, 2]
        self._start = np.searchsorted(at[order, 0], np.arange(shape[0] + 1))   # plane k: [_start[k], _start[k+1])
        self._ball = _ball(radius)
        self.n_rows: int = int(rows.size)                   # rows kept (after `igood`)
        self.n_voxels: int = int(order.size)                # voxels they mark at radius 0
        self.n_hidden: int = self.n_rows - self.n_voxels    # rows that share a voxel with a lower row number

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxels, and the lower row number of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        width = x1 - x0
        for dz, dy, dx in self._ball:                       # nearer groups are painted later, over farther ones
            where, ids = [], []
            for oz, oy, ox in zip(dz.tolist(), dy.tolist(), dx.tolist()):
                p = k - oz                                  # the plane whose points reach plane k by this offset
                if not 0 <= p < self.shape[0]:
                    continue
                a, b = int(self._start[p]), int(self._start[p + 1])
                y, x = self._y[a:b] + oy, self._x[a:b] + ox
                inside = (y >= y0) & (y < y1) & (x >= x0) & (x < x1)
                where.append((y[inside] - y0) * width + (x[inside] - x0))
                ids.append(self._ids[a:b][inside])
            if not where:
                continue
            flat, value = np.concatenate(where), np.concatenate(ids)
            order = np.lexsort((value, flat))
            flat, value = flat[order], value[order]
            first = np.ones(flat.size, bool)
            first[1:] = flat[1:] != flat[:-1]               # of the points equally near a voxel, the lowest row
            out.reshape(-1)[flat[first]] = value[first]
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


def _hdf5(file: File, url: str) -> h5py.File:
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}; {URLS}") from e


def open_array(src: Source, io: IO) -> Array:
    voxel, keep, radius = src.params.get("voxel_um"), src.params.get("igood"), src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if keep is not None and (isinstance(keep, bool) or keep not in (0, 1)):
        raise ValueError(f"params.igood must be 1 (keep the rows the classifier called a cell) or 0 (keep the rows "
                         f"it rejected), or be left out for every row, got {keep!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError(f"{NAME}: {URLS}; got {', '.join(src.urls) or 'no urls'}")

    table: _Table | None = None
    shape: tuple[int, int, int] | None = None
    calls_file: tuple[h5py.File, str] | None = None
    grid_url = ""
    for url in src.urls:
        file = _file(io, url)
        kind = _kind(_head(file))
        if kind == "tiff":
            if shape is not None:
                raise ValueError(f"{NAME}: two TIFFs are bound, {grid_url} and {url}; {URLS}")
            with tifffile.TiffFile(file) as tif:
                shape, grid_url = _grid(tif, url), url
        elif kind == "mat73":
            f = _hdf5(file, url)
            if POINTS in f and table is None:
                with f:
                    table = _Table(f, url)
            elif CALLS in f and calls_file is None and POINTS not in f:
                calls_file = (f, url)
            else:
                with f:
                    twice = f"a second file with {POINTS!r} or {CALLS!r}" if POINTS in f or CALLS in f else \
                        f"a file with neither {POINTS!r} nor {CALLS!r}"
                    raise ValueError(f"{url} is {twice}; {URLS}. The file holds {_variables(f)}")
        elif kind == "mat5":
            raise ValueError(f"{url} is a MATLAB file of version 5 to 7 (not HDF5), which this snippet does not "
                             f"read; {URLS}")
        else:
            raise ValueError(f"{url} is neither a TIFF nor a MATLAB v7.3 (HDF5) file: it starts "
                             f"{_head(file)[:12]!r}; {URLS}")
    if table is None or shape is None:
        missing = " and ".join(w for w, got in ((f"a file with {POINTS!r}", table), ("a TIFF", shape)) if got is None)
        if calls_file is not None:
            calls_file[0].close()
        raise ValueError(f"{NAME}: {missing} is not among the urls; {URLS}; got {', '.join(src.urls)}")

    calls: np.ndarray | None = None
    if calls_file is not None:
        with calls_file[0] as f:
            calls = _calls(f, calls_file[1], table.rows, table.url)
    counts = "" if calls is None else (f"{int(calls.sum())} of the {table.rows} rows have {CALLS} 1 and "
                                       f"{int(table.rows - calls.sum())} have 0")
    if calls is not None and keep is None:
        raise ValueError(f"{calls_file[1]} is bound and params.igood is not set: set igood to 1 to mark the rows "
                         f"the classifier called a cell or to 0 for the rows it rejected ({counts}), or leave the "
                         f"file out of the urls to mark all {table.rows} rows")
    if calls is None and keep is not None:
        raise ValueError(f"params.igood is {keep} and no file with {CALLS!r} is among the urls: add the "
                         f"cell_labels.mat of the folder the points file is in, or leave igood out to mark all "
                         f"{table.rows} rows; {URLS}")

    # the least size of a voxel that puts every row inside the grid: what voxel_um cannot be below
    least = (table.zyx_um.max(axis=0) / np.array(shape)).tolist()
    offered = (f"{table.url} counts x, y, z in voxels of {SIZE} {list(table.pixel_um)} (x, y, z) and its "
               f"{table.rows} rows span, in micrometres from the stack's corner, {table.extent()}; {grid_url} is "
               f"zyx {list(shape)} and states no voxel size, so every row lies inside it only for a voxel_um above "
               f"{max(least):.3f} (z {least[0]:.3f}, y {least[1]:.3f}, x {least[2]:.3f})")
    if isinstance(voxel, bool) or not isinstance(voxel, (int, float)) or not math.isfinite(voxel) or voxel <= 0:
        raise ValueError(f"params.voxel_um must be the edge in micrometres of the TIFF's voxels (one positive "
                         f"number: the stack is isotropic, 20 for sample_register_20um.tif), got {voxel!r}. "
                         f"{offered}")
    at = np.floor(table.zyx_um / float(voxel))
    outside = np.flatnonzero(((at < 0) | (at >= np.array(shape))).any(axis=1))
    if outside.size:
        i = int(outside[0])
        raise ValueError(f"{outside.size} of the {table.rows} rows fall outside the grid with voxel_um {voxel:g}, "
                         f"the first row {i + 1} at zyx {at[i].astype(np.int64).tolist()}. {offered}. A row "
                         "outside the grid is refused, not dropped: the TIFF is not the copy of the stack these "
                         "points were found in, or voxel_um is not its voxel size")
    rows = np.arange(1, table.rows + 1, dtype=np.int64)
    kept = np.flatnonzero(calls == keep) if calls is not None else np.arange(table.rows)
    if not kept.size:
        raise ValueError(f"no row of {table.url} has {CALLS} {keep} ({counts}), so there is nothing to mark")
    return _Points(shape, rows[kept], at[kept].astype(np.int64), radius)
