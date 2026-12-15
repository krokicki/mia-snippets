"""The classes of a per-cell CSV table painted on the cells of the instance map they belong to, as `yx`.

`urls` are two files, in either order, told apart by their first bytes: a single-page TIFF **instance map** (each
pixel the id of its cell, 0 outside cells; integers, or whole numbers stored as floats) and a **CSV table** with
one row per cell: the cell's id in the map, its class as text, and its centroid in the map's pixels counted from 1.

Every pixel of a cell takes the class id the binding gives the cell's class (`classes`); pixels of cells the
table has no row for, and pixels outside cells, are 0. A table that holds the cells of several images is cut to
one of them with `rows`. The centroids are not drawn: they test that the table is this map's.

Plain URLs or zip members; a member that cannot be read by range (a deflated one) is staged whole.
"""
import csv
import math
import re
from collections import Counter
from io import BufferedReader, TextIOWrapper
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
DEFAULTS = {"id_column": "cellLabel", "x_column": "X_cent", "y_column": "Y_cent"}
LISTED = 60                 # the most columns or values an error lists
PAIR_MIN = 20               # centroids a read must hold before it judges whether the table is the map's
MAX_ID = 2**32 - 1
Index = int | slice


def _natural(text: str) -> list:
    """Sort key: digit runs as numbers, so '2' is before '10'."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", text) if p]


def _listing(items: list[str]) -> str:
    more = f", ... and {len(items) - LISTED} more" if len(items) > LISTED else ""
    return ", ".join(items[:LISTED]) + more


def _counts(found: Counter) -> str:
    """'B' (12737 rows), 'CD4 T' (15059 rows), ...: the values of a column, as an error offers them."""
    return _listing([f"{value!r} ({found[value]} rows)" for value in sorted(found, key=_natural)])


def _cells_of(line: str) -> list[str]:
    """The fields of one line. A line without quotes is split at its commas; any other goes through `csv`."""
    line = line.rstrip("\r\n")
    return line.split(",") if '"' not in line else next(csv.reader([line]), [])


def _selected(n: int, sel: Index) -> np.ndarray:
    """The indices along an axis of length `n` that `sel` picks, as numpy would (IndexError out of range)."""
    return np.atleast_1d(np.arange(n)[sel])


def _numbers(texts: list[str], lines: list[int], url: str, column: str) -> np.ndarray:
    try:
        values = np.array(texts, dtype=np.float64).reshape(-1)
        bad = np.flatnonzero(~np.isfinite(values))
    except ValueError:
        values, bad = np.empty(0), np.empty(0, np.int64)
        for i, text in enumerate(texts):
            try:
                float(text)
            except ValueError:
                bad = np.array([i])
                break
    if len(bad):
        i = int(bad[0])
        raise ValueError(f"{url} line {lines[i]}: column {column!r} holds {texts[i][:40]!r}, not a finite number")
    return values


class _Table:
    """The rows of one image: cell ids in rising order with, beside each, its class id and centroid pixel."""

    def __init__(self, fh: BinaryIO, url: str, params: dict, grid: tuple[int, int]):
        text = TextIOWrapper(fh if isinstance(fh, BufferedReader) else BufferedReader(fh, 1 << 20),
                             encoding="utf-8-sig", errors="replace", newline="")
        names = [name.strip() for name in _cells_of(text.readline())]
        offer = f"{url} has the columns {_listing([repr(n) for n in names])}"

        def column(name: object, param: str) -> int:
            if not isinstance(name, str) or names.count(name) != 1:
                raise ValueError(f"params.{param} must name one column of the table, got {name!r}; {offer}")
            return names.index(name)

        id_i, x_i, y_i = (column(params.get(p, DEFAULTS[p]), p) for p in ("id_column", "x_column", "y_column"))
        class_name = params.get("class_column")
        class_i = column(class_name, "class_column")
        rows = params.get("rows", {})
        if not isinstance(rows, dict) or any(isinstance(v, (list, dict)) for v in rows.values()):
            raise ValueError(f"params.rows must be a mapping {{column: value}} that selects the rows of one image, "
                             f"got {rows!r}; {offer}")
        where = [(column(name, "rows"), str(value).strip()) for name, value in rows.items()]
        classes = _class_ids(params.get("classes"))

        ids: list[str] = []
        xs: list[str] = []
        ys: list[str] = []
        kinds: list[str] = []
        lines: list[int] = []
        offered: list[Counter] = [Counter() for _ in where]     # per `rows` column: its values in the table
        n_rows = 0
        for number, line in enumerate(text, start=2):
            if not line.strip():
                continue                # a blank line (the file's last) is not a row
            cells = _cells_of(line)
            if len(cells) != len(names):
                raise ValueError(f"{url} line {number} has {len(cells)} fields, the header has {len(names)}; "
                                 "this snippet reads comma-separated rows, quoted fields without line breaks")
            n_rows += 1
            keep = True
            for (i, value), seen in zip(where, offered):
                cell = cells[i].strip()
                seen[cell] += 1
                keep = keep and cell == value
            if keep:
                ids.append(cells[id_i])
                xs.append(cells[x_i])
                ys.append(cells[y_i])
                kinds.append(cells[class_i].strip())
                lines.append(number)
        if not ids:
            if not where:
                raise ValueError(f"{url}: the table has no rows")
            wanted = " and ".join(f"{names[i]!r} = {value!r}" for i, value in where)
            has = "; ".join(f"column {names[i]!r} holds {_counts(seen)}" for (i, _), seen in zip(where, offered))
            raise ValueError(f"{url}: none of the table's {n_rows} rows has {wanted} (params.rows); {has}")

        found = Counter(kinds)
        unlisted = sorted((k for k in found if k not in (classes or {})), key=_natural)
        if classes is None or unlisted:
            what = ("is missing" if classes is None else
                    f"does not list {_listing([repr(k) for k in unlisted])}")
            raise ValueError(f"params.classes must give every class of column {class_name!r} its class id, as a "
                             f"mapping {{class: id}} of whole numbers from 0 (0 leaves the cell unmarked), and "
                             f"{what}; the {len(ids)} selected rows of {url} hold {_counts(found)}")

        cell_ids = _numbers(ids, lines, url, names[id_i])
        if np.any(cell_ids != np.floor(cell_ids)) or np.any(cell_ids < 1):
            i = int(np.flatnonzero((cell_ids != np.floor(cell_ids)) | (cell_ids < 1))[0])
            raise ValueError(f"{url} line {lines[i]}: column {names[id_i]!r} holds {ids[i][:40]!r}; a cell's id "
                             "in the map is a whole number from 1")
        order = np.argsort(cell_ids, kind="stable")
        self.ids = cell_ids[order].astype(np.int64)
        same = np.flatnonzero(np.diff(self.ids) == 0)
        if len(same):
            first = int(self.ids[same[0]])
            hint = ("" if where else " If the table holds the cells of several images, select one with "
                    f"params.rows {{column: value}}; {offer}.")
            raise ValueError(f"{url}: {len(same)} of the {len(ids)} selected rows repeat the cell id of another "
                             f"row (id {first} in column {names[id_i]!r} first), so the rows are not the cells "
                             f"of one image.{hint}")
        self.class_ids = np.array([classes[k] for k in kinds], dtype=np.int64)[order]

        # centroids count pixels from 1 (MATLAB's regionprops): pixel n is at coordinate n + 1, and a centroid
        # between two pixels belongs to the one it is nearer to
        px = np.floor(_numbers(xs, lines, url, names[x_i]) + 0.5).astype(np.int64) - 1
        py = np.floor(_numbers(ys, lines, url, names[y_i]) + 0.5).astype(np.int64) - 1
        ny, nx = grid
        outside = np.flatnonzero((px < 0) | (px >= nx) | (py < 0) | (py >= ny))
        if len(outside):
            i = int(outside[0])
            raise ValueError(f"{url}: {len(outside)} of the {len(ids)} selected rows have their centroid outside "
                             f"the map's {nx} x {ny} pixels (x 1..{nx}, y 1..{ny}), the first is line {lines[i]}: "
                             f"{names[x_i]}={xs[i][:20]}, {names[y_i]}={ys[i][:20]}; the rows are not this map's "
                             "cells, or the columns are not centroids in its pixels counted from 1")
        self.rows, self.cols = py[order], px[order]
        self.n_cells = len(ids)
        self.classes = classes


def _class_ids(classes: object) -> dict[str, int] | None:
    """params.classes as {class text: id}; None when it is not set, so the error can list the table's classes."""
    if classes is None:
        return None
    if not isinstance(classes, dict) or not classes:
        raise ValueError(f"params.classes must be a mapping {{class: id}}, got {classes!r}")
    out: dict[str, int] = {}
    for name, number in classes.items():
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= MAX_ID:
            raise ValueError(f"params.classes: the id of {name!r} must be a whole number from 0 to {MAX_ID}, "
                             f"got {number!r}")
        key = str(name).strip()
        if key in out:
            raise ValueError(f"params.classes names the class {key!r} twice")
        out[key] = number
    return out


class _Map:
    """A single-page YX TIFF of cell ids. Rows are read where they lie when the page is stored uncompressed in
    one run of bytes; any other page is decoded whole on the first read and kept."""

    def __init__(self, fh: BinaryIO, url: str):
        self._fh, self._url = fh, url
        self._tif = tifffile.TiffFile(fh)
        series = self._tif.series[0]
        if len(self._tif.series) != 1 or len(series.pages) != 1 or series.axes != "YX":
            raise ValueError(f"{url}: the TIFF has {len(self._tif.series)} series, the first with "
                             f"{len(series.pages)} pages and axes {series.axes!r} {tuple(series.shape)}; this "
                             "snippet reads an instance map of one single-page YX image")
        self._page = self._tif.pages[0]
        dtype = np.dtype(self._page.dtype)
        if dtype.kind not in "iuf":
            raise ValueError(f"{url}: the TIFF's dtype is {dtype}; an instance map holds whole numbers")
        self.shape = (int(series.shape[0]), int(series.shape[1]))
        self._stored = dtype.newbyteorder(self._tif.byteorder)
        self._offset = int(self._page.dataoffsets[0]) if self._page.is_contiguous else None
        self._whole: np.ndarray | None = None

    def rows(self, first: int, stop: int) -> np.ndarray:
        """Rows first..stop-1 of the map, all columns, as int64 cell ids."""
        if self._offset is None:
            if self._whole is None:
                self._whole = np.asarray(self._page.asarray()).reshape(self.shape)
            block = self._whole[first:stop]
        else:
            width = self.shape[1] * self._stored.itemsize
            self._fh.seek(self._offset + first * width)
            data = self._fh.read((stop - first) * width)
            if len(data) != (stop - first) * width:
                raise ValueError(f"{self._url}: the TIFF ends inside rows {first}..{stop - 1} of its page")
            block = np.frombuffer(data, self._stored).reshape(stop - first, self.shape[1])
        if block.dtype.kind == "f" and not (np.isfinite(block).all() and np.array_equal(block, np.floor(block))):
            raise ValueError(f"{self._url}: rows {first}..{stop - 1} hold values that are not whole numbers; the "
                             "TIFF is not an instance map of cell ids")
        if block.size and block.min() < 0:
            raise ValueError(f"{self._url}: rows {first}..{stop - 1} hold the negative value {block.min()}; the "
                             "TIFF is not an instance map of cell ids")
        return block.astype(np.int64)


class _CellClasses:
    def __init__(self, cells: _Table, cell_map: _Map, table_url: str):
        self._cells, self._map, self._url = cells, cell_map, table_url
        top = max(cells.classes.values())
        self.axes, self.shape = "yx", cell_map.shape
        self.dtype = np.dtype("uint8" if top < 2**8 else "uint16" if top < 2**16 else "uint32")
        self.voxel_size_nm = None       # the table states none, and the map's header is not consulted for it
        self.access = "file"            # the table is read whole at open; a read takes the map's rows it needs
        self.n_cells = cells.n_cells    # the rows painted: the cells of this image that have a class

    def read(self, region: dict[str, Index]) -> np.ndarray:
        ys, xs = (_selected(n, region.get(ax, slice(None))) for n, ax in zip(self.shape, "yx"))
        out = np.zeros((len(ys), len(xs)), self.dtype)
        if out.size:
            first = int(ys.min())
            ids = self._map.rows(first, int(ys.max()) + 1)[np.ix_(ys - first, xs)]
            cells = self._cells
            at = np.minimum(np.searchsorted(cells.ids, ids), len(cells.ids) - 1)
            out = np.where(cells.ids[at] == ids, cells.class_ids[at], 0).astype(self.dtype)
            self._check_pairing(ids, ys, xs)
        drop = tuple(i for i, ax in enumerate("yx") if not isinstance(region.get(ax, slice(None)), slice))
        return out.reshape([n for i, n in enumerate(out.shape) if i not in drop])

    def _check_pairing(self, ids: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> None:
        """A cell's centroid lies in the cell, save for the few that are bent around it: where the map does not
        hold the row's id at the row's centroid for most rows, the table is another image's."""
        cells = self._cells
        where_y, where_x = np.full(self.shape[0], -1), np.full(self.shape[1], -1)
        where_y[ys], where_x[xs] = np.arange(len(ys)), np.arange(len(xs))      # grid index -> index in `ids`
        oy, ox = where_y[cells.rows], where_x[cells.cols]
        inside = (oy >= 0) & (ox >= 0)
        n = int(inside.sum())
        hits = int((ids[oy[inside], ox[inside]] == cells.ids[inside]).sum())
        if n >= PAIR_MIN and hits * 2 < n:
            raise ValueError(f"{self._url}: of the {n} rows whose centroid lies in the region read, only {hits} "
                             "have their own cell id in the map at that pixel; the table's rows are not the "
                             "cells of this map (another image's rows or map, or the TIFF is not the instance "
                             "map the ids are from)")


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the CSV table of the cells and the single-page TIFF "
                         f"instance map their ids are from, got {len(src.urls)}")
    tiffs: list[tuple[BinaryIO, str]] = []
    tables: list[tuple[BinaryIO, str]] = []
    for url in src.urls:
        fh = _open(io, url)
        magic = fh.read(4)
        fh.seek(0)
        (tiffs if magic in TIFF_MAGIC else tables).append((fh, url))
    if len(tiffs) != 1:
        raise ValueError(f"{len(tiffs)} of the two urls are TIFFs; exactly one must be, the instance map, and "
                         "the other the CSV table of its cells")
    cell_map = _Map(*tiffs[0])
    fh, url = tables[0]
    if not math.prod(cell_map.shape):
        raise ValueError(f"{tiffs[0][1]}: the TIFF has no pixels")
    return _CellClasses(_Table(fh, url, src.params, cell_map.shape), cell_map, url)
