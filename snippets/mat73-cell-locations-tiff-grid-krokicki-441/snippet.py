"""A label only: the rows of one LightSuite cell table (`cell_locations_sample.mat`, a MATLAB v7.3 file, which is
HDF5: the variable `cell_locations`, one row per detected candidate, and `pixel_size_um`) marked as points on the
grid of the downsampled multi-page TIFF stack of the same sample (`sample_register_20um.tif`), as a `zyx` label.

`urls` are the table, the stack and, optionally, the sample's `cell_labels.mat` (the variable `igood`, one 0/1 per
row of the table: the CNN's call "this candidate is a soma"), in any order. What a url is is read from the file: the
stack starts as a TIFF, the table is the HDF5 file that holds `cell_locations`, the labels the one that holds
`igood`. Of the stack only the header is read (its pages and their rows and columns, as tiff-zip-member-krokicki-17
shapes it for the raw), never a pixel; `open_array` reads that, the first three columns of the table and `igood`.

A row marks one voxel, every other voxel is 0. Its first three columns are x, y and z in pixels of the
full-resolution stack, counted from 1 as MATLAB counts them (pixel 1 is centred on 1.0 and reaches from 0.5 to 1.5),
and `pixel_size_um` is the size of such a pixel along x, y and z. The grid's voxel is `voxel_um` on every axis (the
param: neither file states it), and voxel k of the grid, counted from 0, covers k * voxel_um to (k + 1) * voxel_um
from the first edge of the full-resolution stack:

    column  x = floor((cell_locations[:, 0] - 0.5) * pixel_size_um[0] / voxel_um)
    row     y = floor((cell_locations[:, 1] - 0.5) * pixel_size_um[1] / voxel_um)
    page    z = floor((cell_locations[:, 2] - 0.5) * pixel_size_um[2] / voxel_um)

Measured on the pixels of a stack, see the README. `mark` chooses what is marked: every row with its 1-based row
number (`rows`), only the rows whose igood is 1 with their row number (`cells`), or every row with its class, 1 for
igood 0 and 2 for igood 1 (`classes`). `read` paints only the region it is asked for; nothing is kept between reads.
"""
import math
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
HDF5 = b"\x89HDF\r\n\x1a\n"
MAT73, MAT5 = b"MATLAB 7.3 MAT-file", b"MATLAB 5.0 MAT-file"
TABLE, PIXEL, COLUMNS, GOOD = "cell_locations", "pixel_size_um", "cell_locations_columns", "igood"
XYZ = ("x_px", "y_px", "z_px")          # what the first three columns are called where the file names its columns
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}   # tifffile letter -> zyx, as tiff-zip-member-krokicki-17
MARKS = {"rows": "every row of the table, each with its 1-based row number",
         "cells": f"only the rows whose {GOOD} is 1, each with its 1-based row number in the table (needs the "
                  "labels url)",
         "classes": f"every row with its class, 1 = {GOOD} 0 (a candidate the CNN rejected) and 2 = {GOOD} 1 (a "
                    "soma by the CNN) (needs the labels url)"}
SHOWN = 40                              # entries listed in an error at most
READS = (f"this snippet reads one LightSuite cell table (a MATLAB v7.3 file with the variables {TABLE}, one row per "
         f"candidate whose first three columns are x, y, z in pixels of the full-resolution stack, and {PIXEL}, the "
         f"size of such a pixel), the downsampled multi-page TIFF stack of the same sample and, optionally, the "
         f"sample's labels (a MATLAB v7.3 file with the variable {GOOD}, one 0/1 per row of the table)")
Index = int | slice


def _file(io: IO, url: str) -> BinaryIO | Path:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return io.fetch(url)


def _head(file: BinaryIO | Path, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    if isinstance(file, Path):
        with open(file, "rb") as f:
            return f.read(n)
    file.seek(0)
    head = file.read(n)
    file.seek(0)                # tifffile reads a file object from where it stands
    return head


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _folder(url: str) -> str:
    """The name of the folder a file lies in: the last one of a zip member's path or of a url's."""
    parts = url.rsplit("::", 1)[-1].rstrip("/").split("/")
    return parts[-2] if len(parts) > 1 else ""


def _grid(file: BinaryIO | Path, url: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of a TIFF stack, from its header: tifffile's first series without its axes of
    length 1, which must be a z axis (Z, or the I and Q of pages that say nothing more), Y and X."""
    with tifffile.TiffFile(file) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        if "".join(AXIS.get(a, "?") for a, _ in kept) != "zyx":
            raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} pages; "
                             "the stack must be planes of one grey channel, one page per z plane (zyx, as "
                             "tiff-zip-member-krokicki-17 reads it for the raw): the table's points are 3D")
        return kept[0][1], kept[1][1], kept[2][1]


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise ValueError(f"{url}: starts as an HDF5 file, but h5py cannot open it ({e})") from None


def _offers(f: h5py.File) -> str:
    """The variables of a MATLAB v7.3 file (the HDF5 root's members without MATLAB's own `#refs#` and
    `#subsystem#`), each with its MATLAB class, dtype and stored shape."""
    out = []
    for name in sorted(k for k in f.keys() if not k.startswith("#")):
        item = f.get(name)
        if isinstance(item, h5py.Dataset):
            cls = item.attrs.get("MATLAB_class", b"")
            cls = cls.decode("ascii", "replace") if isinstance(cls, bytes) else str(cls)
            out.append(f"{name[:60]} ({cls or 'no MATLAB class'}, {item.dtype}, stored {tuple(item.shape)})")
        else:
            out.append(f"{name[:60]}/ (a group)")
    more = f"; ... {len(out) - SHOWN} more" if len(out) > SHOWN else ""
    return ("; ".join(out[:SHOWN]) + more) or "no variable"


def _matlab_class(d: h5py.Dataset) -> str:
    cls = d.attrs.get("MATLAB_class", b"")
    return cls.decode("ascii", "replace") if isinstance(cls, bytes) else str(cls)


def _column_names(f: h5py.File, url: str) -> list[str] | None:
    """The names in `cell_locations_columns` (a MATLAB cell array of char rows), or None when the file has none."""
    d = f.get(COLUMNS)
    if d is None:
        return None
    names: list[str] = []
    try:
        if not isinstance(d, h5py.Dataset) or _matlab_class(d) != "cell":
            raise TypeError("not a MATLAB cell array")
        for ref in np.asarray(d[()]).ravel()[:SHOWN].tolist():
            text = f[ref]
            if not isinstance(text, h5py.Dataset) or _matlab_class(text) != "char" or text.size > 200:
                raise TypeError("a cell that is not a short char row")
            names.append("".join(chr(int(c)) for c in np.asarray(text[()]).ravel().tolist()))
    except (TypeError, ValueError, KeyError, OSError) as e:
        raise ValueError(f"{url}: {COLUMNS} does not read as a cell array of column names ({e}); the file holds "
                         f"{_offers(f)}") from None
    return names


def _table(f: h5py.File, url: str) -> tuple[np.ndarray, np.ndarray, int]:
    """(x y z of every row as float64, shape (3, rows); pixel_size_um as three numbers; the number of columns)."""
    d, p = f.get(TABLE), f.get(PIXEL)
    if not isinstance(d, h5py.Dataset) or not isinstance(p, h5py.Dataset):
        missing = " and ".join(k for k, v in ((TABLE, d), (PIXEL, p)) if not isinstance(v, h5py.Dataset))
        raise ValueError(f"{url}: the file has no variable {missing}; it holds {_offers(f)}. {READS}")
    cls = _matlab_class(d)
    if "MATLAB_empty" in d.attrs:
        raise ValueError(f"{url}: {TABLE} is an empty MATLAB array: no candidate was detected in this sample. "
                         "There is nothing to mark; bind a sample that has rows")
    # MATLAB stores an N x C matrix reversed, as (C, N): the stored first axis is the table's columns
    if cls not in ("single", "double") or d.ndim != 2 or d.shape[0] < 3 or d.shape[1] < 1:
        raise ValueError(f"{url}: {TABLE} is MATLAB class {cls or 'none'}, {d.dtype}, stored {tuple(d.shape)}; it "
                         "must be a MATLAB single or double matrix of N rows by at least 3 columns (x, y, z first), "
                         f"which a v7.3 file stores as (columns, N). The file holds {_offers(f)}")
    names = _column_names(f, url)
    if names is not None and (len(names) != d.shape[0] or tuple(names[:3]) != XYZ):
        raise ValueError(f"{url}: {COLUMNS} names the table's {d.shape[0]} columns {names}; this snippet reads a "
                         f"table whose first three columns are {', '.join(XYZ)} (pixels of the full-resolution "
                         "stack)")
    pixel = np.asarray(p[()], np.float64).ravel() if p.dtype.kind in "iuf" and p.size == 3 else None
    if pixel is None or not (np.isfinite(pixel).all() and (pixel > 0).all()):
        raise ValueError(f"{url}: {PIXEL} is {p.dtype}, stored {tuple(p.shape)}"
                         + (f", values {pixel.tolist()}" if pixel is not None else "")
                         + "; it must be three sizes above 0, the full-resolution pixel along x, y and z in um")
    xyz = np.asarray(d[:3, :], np.float64)
    bad = np.flatnonzero(~np.isfinite(xyz).all(axis=0))
    if bad.size:
        row = int(bad[0])
        raise ValueError(f"{url}: {bad.size} of the table's {xyz.shape[1]} rows have an x, y or z that is NaN or "
                         f"infinite, the first row {row + 1} with {xyz[:, row].tolist()}; such a row has no voxel")
    return xyz, pixel, int(d.shape[0])


def _good(f: h5py.File, url: str, rows: int, table: str) -> np.ndarray:
    """`igood` as one bool per row of the table."""
    d = f.get(GOOD)
    if not isinstance(d, h5py.Dataset) or "MATLAB_empty" in d.attrs or d.dtype.kind not in "biu":
        raise ValueError(f"{url}: the file has no variable {GOOD} of 0/1 values; it holds {_offers(f)}")
    if d.size != rows:
        raise ValueError(f"{url}: {GOOD} has {d.size} values (stored {tuple(d.shape)}) and the table {_name(table)} "
                         f"has {rows} rows; {GOOD} is one value per row of the table of the same sample, in the "
                         "table's order. Bind the labels and the table of one sample")
    values = np.asarray(d[()]).ravel()
    if not np.isin(values, (0, 1)).all():
        found = np.unique(values)
        raise ValueError(f"{url}: {GOOD} holds the values {found[:SHOWN].tolist()}; it must be a MATLAB logical, 0 "
                         "(not a cell) or 1 (a soma by the CNN)")
    return values.astype(bool)


class _Points:
    """zyx: the value of each marked voxel; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None   # neither file states the grid's voxel: it is the binding's param

    def __init__(self, shape: tuple[int, int, int], z: np.ndarray, y: np.ndarray, x: np.ndarray, values: np.ndarray,
                 rank: np.ndarray, dtype: np.dtype) -> None:
        """Rows at (z, y, x) with their `values`; of the rows at one voxel the one of the lowest `rank` is kept."""
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        nz, ny, nx = shape
        plane = z * ny + y                                      # (z, y) as one key, then x: sorted by voxel
        order = np.lexsort((rank, x, plane))
        planes, columns = plane[order], x[order]
        first = np.ones(len(order), bool)
        first[1:] = (planes[1:] != planes[:-1]) | (columns[1:] != columns[:-1])
        self.n_rows, self.n_voxels = len(order), int(first.sum())     # rows marked, and the voxels they mark
        keep = order[first]
        self._y, self._x = y[keep].astype(np.int32), x[keep].astype(np.int32)
        self._values = values[keep].astype(dtype)
        self._start = np.searchsorted(z[keep], np.arange(nz + 1))     # plane k is points _start[k].._start[k + 1]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise ValueError(f"the region names the axes {unknown}; this array has {self.axes}")
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        # where each row and column of the grid stands in the region, -1 when it is not asked for
        row_at, col_at = np.full(self.shape[1], -1, np.int64), np.full(self.shape[2], -1, np.int64)
        row_at[np.arange(rows.start, rows.stop, rows.step)] = np.arange(len(rows))
        col_at[np.arange(cols.start, cols.stop, cols.step)] = np.arange(len(cols))
        for n, k in enumerate(planes):
            a, b = int(self._start[k]), int(self._start[k + 1])
            if a == b:
                continue
            oy, ox = row_at[self._y[a:b]], col_at[self._x[a:b]]
            inside = (oy >= 0) & (ox >= 0)
            out[n, oy[inside], ox[inside]] = self._values[a:b][inside]     # one point a voxel: no order to mind
        return out.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    mark = src.params.get("mark", "rows")
    if not isinstance(mark, str) or mark not in MARKS:
        raise ValueError(f"params.mark must be one of {', '.join(f'{k!r} ({v})' for k, v in MARKS.items())}; got "
                         f"{mark!r}")
    voxel = src.params.get("voxel_um")
    if voxel is not None and (isinstance(voxel, bool) or not isinstance(voxel, (int, float))
                              or not math.isfinite(voxel) or voxel <= 0):
        raise ValueError(f"params.voxel_um must be a number of um above 0 (the edge of a voxel of the TIFF's grid, "
                         f"20 for sample_register_20um.tif), got {voxel!r}")

    stacks: list[tuple[str, BinaryIO | Path]] = []
    tables: list[tuple[str, h5py.File]] = []
    labels: list[tuple[str, h5py.File]] = []
    seen: list[str] = []
    for given in src.urls:
        for url in io.expand(given):            # a glob url as its files; any other url as itself
            file = _file(io, url)
            head = _head(file, 32)
            if head[:4] in TIFF:
                stacks.append((url, file))
                seen.append(f"{url}: a TIFF")
            elif head.startswith(HDF5) or head.startswith(MAT73):
                f = _hdf5(file, url)
                which = TABLE if TABLE in f else GOOD if GOOD in f else None
                seen.append(f"{url}: a MATLAB v7.3 (HDF5) file holding {_offers(f)}")
                if which is None:
                    raise ValueError(f"{url}: the file holds neither {TABLE} nor {GOOD}; it holds {_offers(f)}. "
                                     f"{READS}")
                (tables if which == TABLE else labels).append((url, f))
            elif head.startswith(MAT5):
                raise ValueError(f"{url}: a MATLAB file of version 5 to 7 ({head[:19]!r}), not a v7.3 file; {READS}. "
                                 "A v7.3 file is HDF5 and is read with h5py; the older format is not read here")
            else:
                raise ValueError(f"{url}: starts {head[:16]!r}, neither a TIFF nor a MATLAB v7.3 (HDF5) file; "
                                 f"{READS}")
    if len(stacks) != 1 or len(tables) != 1 or len(labels) > 1:
        raise ValueError(f"the urls are {len(stacks)} TIFF file(s), {len(tables)} file(s) holding {TABLE} and "
                         f"{len(labels)} holding {GOOD}; {READS}: bind exactly one stack and one table, and at "
                         "most one labels file, of one sample. " + "; ".join(seen[:SHOWN]))
    (stack, tiff), (table, tf) = stacks[0], tables[0]
    folders = {_folder(url): url for url in [stack, table] + [u for u, _ in labels]}
    if len(folders) > 1:
        raise ValueError("the urls lie in different folders (" + ", ".join(sorted(folders)) + "): LightSuite keeps "
                         "a sample's table, labels and stack in one folder named after the sample, and a table "
                         "marked on another sample's stack is not detected by its numbers (the stacks are of "
                         "similar sizes). Bind the files of one sample: " + "; ".join(sorted(folders.values())))
    if mark != "rows" and not labels:
        raise ValueError(f"params.mark is {mark!r}, which needs the sample's labels: add the url of the file that "
                         f"holds {GOOD} (cell_labels.mat in the table's folder, {_folder(table)!r}), or leave "
                         "params.mark out to mark every row of the table")
    if mark == "rows" and labels:
        raise ValueError(f"a labels file is bound ({labels[0][0]}) and params.mark is 'rows', which does not read "
                         f"it. Set params.mark to 'cells' ({MARKS['cells']}) or 'classes' ({MARKS['classes']}), or "
                         "leave the labels url out")

    xyz, pixel, columns = _table(tf, table)
    tf.close()
    rows = xyz.shape[1]
    good = None
    if labels:
        good = _good(labels[0][1], labels[0][0], rows, table)
        labels[0][1].close()
        if mark == "cells" and not good.any():
            raise ValueError(f"{labels[0][0]}: {GOOD} is 0 for all {rows} rows: the CNN accepted no candidate of "
                             "this sample, so params.mark 'cells' has nothing to mark")
    nz, ny, nx = _grid(tiff, stack)
    if not isinstance(tiff, Path):
        tiff.close()

    um = (xyz - 0.5) * pixel[:, None]       # from the first edge of the full-resolution stack: pixels count from 1
    reach = (xyz.max(axis=1) - 0.5) * pixel
    least = reach / np.array([nx, ny, nz])  # the voxel below which the farthest point leaves the grid, per axis
    states = (f"The table ({_name(table)}, {rows} rows of {columns} columns) states {PIXEL} = {pixel.tolist()} for "
              f"x, y, z, and its points reach x {xyz[0].max():.1f}, y {xyz[1].max():.1f}, z {xyz[2].max():.1f} "
              f"pixels, which is {reach[0]:.1f}, {reach[1]:.1f}, {reach[2]:.1f} um; the stack ({_name(stack)}) is "
              f"{nx} columns, {ny} rows and {nz} pages, so the points fit it with a voxel of more than "
              f"{least[0]:.2f} (x), {least[1]:.2f} (y), {least[2]:.2f} (z) um")
    if voxel is None:
        raise ValueError("params.voxel_um is required: the edge in um of a voxel of the TIFF's grid, the same on "
                         "its three axes. Neither file states it. " + states + ". Take it from the record "
                         "(imaging.voxel_size_nm / 1000) or the stack's name (sample_register_20um.tif: 20), not "
                         "from these numbers: they are only a lower bound")
    index = np.floor(um / float(voxel)).astype(np.int64)
    x, y, z = index[0], index[1], index[2]
    outside = np.flatnonzero(~((z >= 0) & (z < nz) & (y >= 0) & (y < ny) & (x >= 0) & (x < nx)))
    if outside.size:
        row = int(outside[0])
        raise ValueError(f"{outside.size} of the table's {rows} rows lie outside the stack with params.voxel_um "
                         f"{voxel:g}, the first row {row + 1} at x {xyz[0, row]:.2f}, y {xyz[1, row]:.2f}, z "
                         f"{xyz[2, row]:.2f} pixels = column {int(x[row])}, row {int(y[row])}, page {int(z[row])}. "
                         + states + ". Either params.voxel_um is not the grid's voxel or the table is not of this "
                         "stack: bind the stack of the table's own sample")

    number = np.arange(1, rows + 1, dtype=np.int64)
    ids = np.dtype("uint16" if rows <= 65535 else "uint32")      # a row number, whatever rows are marked
    if mark == "classes":       # of the rows at one voxel the soma: the higher class first
        return _Points((nz, ny, nx), z, y, x, good.astype(np.int64) + 1, -good.astype(np.int64), np.dtype("uint8"))
    if mark == "cells":         # of the rows at one voxel the first: the lower row number
        z, y, x, number = z[good], y[good], x[good], number[good]
    return _Points((nz, ny, nx), z, y, x, number, number, ids)
