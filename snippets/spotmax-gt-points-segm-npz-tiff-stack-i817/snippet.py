"""One position of a SpotMAX / Cell-ACDC ground-truth folder (`<...>/Position_N/Images/`): a channel's TIFF z-stack,
or one of its two kinds of annotation presented on that stack's grid.

The urls of an array say which it is. Each file is recognised by its first bytes, never by its name:

- the TIFF alone: the stack itself, `zyx` (one page: `yx`) with the file's dtype;
- the TIFF and a spot table (`<stem>_<annotator>_<channel>_gt_manual.csv`, columns `z`, `y`, `x` in voxels of the
  stack, counted from 0): a label with the stack's shape, 0 where there is no spot and the spot's id in the voxel
  that holds its centre (with `radius`, in a disc around it on the centre's plane);
- the TIFF and a cell segmentation (`<stem>_segm.npz`, one integer array): a label with the stack's shape. A 3-D
  array (z, y, x) is the label as stored. A 2-D array (y, x), which Cell-ACDC writes when the cells were
  segmented on one plane or projection of the stack (`segm_isSegm3D,False` in the position's metadata.csv), is
  **the same plane at every z**: the mask says where a cell is in y and x and nothing about its extent in z.

A position's `<stem>_metadata.csv` (`Description,values` rows) may be added to any of the three: its
`PhysicalSizeZ/Y/X` (micrometres) are then the voxel size, instead of the TIFF's ImageJ calibration.

`open_array` reads the TIFF's header, the tables whole (text, kB) and of the `.npz` its zip directory and `.npy`
header. `read` takes the rows it is asked for: by range from an uncompressed stack, and from the deflated `.npz`
by inflating from the nearest plane it has passed before.
"""
import csv
import math
import struct
import zipfile
import zlib
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "spotmax-gt-points-segm-npz-tiff-stack-i817"
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
ZIP_MAGIC = b"PK\x03\x04"
NPY_MAGIC = b"\x93NUMPY"
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}       # tifffile's letter -> ours
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,     # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
META_HEADER = ["Description", "values"]     # the first line of a Cell-ACDC metadata.csv
ID_COLUMNS = ("id", "spot_id")              # the table's own spot numbers, in the order they are looked for
TABLE_MAX = 64 << 20        # bytes: a spot table is kB; more than this is not one
RADIUS_MAX = 1024
LOCAL_HEADER = 30           # bytes of a zip local file header before its name and extra field
PIECE = 1 << 22             # bytes inflated at a time
FEED = 1 << 15              # compressed bytes offered to the inflater at a time
MARKS = 256                 # inflater states kept for one array, at most
LISTED = 30                 # names shown in an error
Index = int | slice


class _File:
    """One url: read by range where `io.open` can, otherwise staged whole with `io.fetch` (a deflated zip member,
    a server without Range)."""

    def __init__(self, io: IO, url: str) -> None:
        self._io, self.url = io, url
        self._path: Path | None = None
        try:
            with self.open() as fh:
                self.head: bytes = fh.read(8)
        except NeedsFetch:
            self._path = io.fetch(url)
            with self.open() as fh:
                self.head = fh.read(8)
        if not self.head:
            self.kind = "empty"
        elif self.head[:4] in TIFF_MAGIC:
            self.kind = "tiff"
        elif self.head[:4] == ZIP_MAGIC:
            self.kind = "npz"
        elif self.head[:6] == NPY_MAGIC:
            self.kind = "npy"
        elif self.head.lstrip()[:1] == b"<":
            self.kind = "html"      # what a server sends for a url that is a directory there, or in place of an error
        else:
            self.kind = "text"      # until it is decoded: `_table` refuses a binary file

    @property
    def staged(self) -> bool:
        return self._path is not None

    def open(self) -> BinaryIO:
        return self._path.open("rb") if self._path is not None else self._io.open(self.url)


def _exactly(fh: BinaryIO, length: int) -> bytes:
    """`length` bytes from `fh`, or fewer only when it ends: a read may return less than it was asked for."""
    parts: list[bytes] = []
    while length:
        part = fh.read(length)
        if not part:
            break
        parts.append(part)
        length -= len(part)
    return b"".join(parts)


def _picked(axes: str, shape: tuple[int, ...], region: dict[str, Index]) -> tuple[dict[str, Index], list[np.ndarray]]:
    """(the selection of each axis, the indices it picks as numpy would): an int out of range raises IndexError."""
    sel = {a: region.get(a, slice(None)) for a in axes}
    return sel, [np.atleast_1d(np.arange(n)[sel[a]]) for a, n in zip(axes, shape)]


def _squeezed(out: np.ndarray, axes: str, sel: dict[str, Index]) -> np.ndarray:
    """`out`, which has every axis, without those indexed with an int, as numpy indexing drops them."""
    return out[tuple(slice(None) if isinstance(sel[a], slice) else 0 for a in axes)]


# ---------------------------------------------------------------------------------------------- the stack

class _Grid:
    """What the TIFF's header says: the axes, shape and dtype of its first series, and its voxel size."""

    def __init__(self, f: _File) -> None:
        self.f = f
        self.fh = f.open()
        try:
            self.tif = tifffile.TiffFile(self.fh)
        except Exception as e:
            self.fh.close()
            raise ValueError(f"{f.url}: the file starts as a TIFF but its header cannot be read: "
                             f"{type(e).__name__}: {e}") from None
        s = self.tif.series[0]
        keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
        self.axes = "".join(AXIS.get(s.axes[i], "?") for i in keep)
        self.shape: tuple[int, ...] = tuple(int(s.shape[i]) for i in keep)
        if self.axes not in ("zyx", "yx"):
            self.close()
            raise ValueError(f"{f.url}: the TIFF's first series has axes {s.axes!r} {tuple(s.shape)}; {NAME} reads "
                             "a ZYX stack of single-sample planes (or one YX page), one channel per file as "
                             "Cell-ACDC writes them, not channels, RGB samples or time points")
        self.dtype = np.dtype(s.dtype).newbyteorder("=")
        self.truncated = bool(s.is_truncated)
        self.voxel_size_nm = self._calibration()

    def _calibration(self) -> dict[str, float] | None:
        """ImageJ's unit, the X/YResolution tags (pixels per unit) and spacing; None without a unit of length."""
        meta = self.tif.imagej_metadata if self.tif.is_imagej else None
        if not meta or meta.get("unit") not in NM:
            return None
        scale, tags, out = NM[meta["unit"]], self.tif.pages[0].tags, {}
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        if "z" in self.axes and meta.get("spacing"):
            out["z"] = float(meta["spacing"]) * scale
        return out or None

    def close(self) -> None:
        self.tif.close()
        self.fh.close()


class _Stack:
    """The TIFF's own planes: plane z is page z of the first series. A page stored uncompressed in one run of
    bytes is read by rows; any other page is decoded whole by tifffile."""

    def __init__(self, grid: _Grid, voxel_size_nm: dict[str, float] | None) -> None:
        self._g, self._f, self._tif = grid, grid.f, grid.tif
        self.axes, self.shape, self.dtype, self.voxel_size_nm = grid.axes, grid.shape, grid.dtype, voxel_size_nm
        if grid.truncated:
            n = self.shape[0]
            grid.close()
            raise ValueError(f"{self._f.url}: the file has one IFD for the {n} planes of its series (an ImageJ "
                             f"stack over 4 GB); {NAME} reads a page per plane")
        self._stored = np.dtype(self._tif.series[0].dtype).newbyteorder(self._tif.byteorder)
        self._runs: dict[int, int | None] = {}      # page -> where its rows start in the file, None: decode it
        self.access = "file" if self._f.staged else "chunk" if self._run(0) is not None else "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the file's handle goes with the array
        self._g.close()

    def _run(self, k: int) -> int | None:
        """The file offset of page k's first row when its rows lie there one after another, as stored values."""
        if k not in self._runs:
            try:
                first, page = self._tif.pages[0], self._tif.pages[k]
            except IndexError:
                raise ValueError(f"{self._f.url}: the file has no page {k}, though its series has "
                                 f"{self.shape[0]} planes; {NAME} reads a page per plane") from None
            ny, nx = self.shape[-2:]
            offsets, counts = list(page.dataoffsets), list(page.databytecounts)
            plain = (first.compression == 1 and first.predictor == 1 and not first.is_tiled
                     and first.samplesperpixel == 1 and first.fillorder == 1
                     and first.bitspersample == self._stored.itemsize * 8 and self._stored.kind in "iuf"
                     and tuple(page.shape) == (ny, nx)
                     and sum(counts) == ny * nx * self._stored.itemsize
                     and all(o + c == nxt for o, c, nxt in zip(offsets, counts, offsets[1:])))
            self._runs[k] = int(offsets[0]) if plain else None
        return self._runs[k]

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of page k, native byte order."""
        ny, nx = self.shape[-2:]
        start = self._run(k)
        if start is None:
            plane = np.asarray(self._tif.asarray(key=k, series=0)).reshape(ny, nx)
            return plane[lo:hi].astype(self.dtype, copy=False)
        row = nx * self._stored.itemsize
        with self._f.open() as fh:              # its own handle: a read is a seek and a read, on any thread
            fh.seek(start + lo * row)
            data = _exactly(fh, (hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise ValueError(f"{self._f.url}: the file ends inside plane {k}")
        return np.frombuffer(data, self._stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel, picked = _picked(self.axes, self.shape, region)
        zs, ys, xs = ([np.zeros(1, np.int64)] + picked)[-3:]
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            lo, hi = int(ys.min()), int(ys.max()) + 1
            for i, z in enumerate(zs.tolist()):
                out[i] = self._rows(z, lo, hi)[np.ix_(ys - lo, xs)]
        if "z" not in self.axes:
            out = out[0]
        return _squeezed(out, self.axes, sel)


# ---------------------------------------------------------------------------------------------- the tables

def _table(f: _File, what: str) -> tuple[list[str], list[list[str]]]:
    """(column names, data rows) of a CSV; a blank line is not a row."""
    with f.open() as fh:
        data = fh.read(TABLE_MAX + 1)
    if len(data) > TABLE_MAX:
        raise ValueError(f"{f.url}: more than {TABLE_MAX} bytes, not {what}")
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{f.url}: neither a TIFF, an .npz nor a text table: its first bytes are "
                         f"{data[:8]!r}") from None
    rows = [r for r in csv.reader(text.splitlines()) if any(cell.strip() for cell in r)]
    if not rows:
        raise ValueError(f"{f.url}: the table is empty: no header line")
    return [cell.strip() for cell in rows[0]], rows[1:]


def _metadata(f: _File, rows: list[list[str]], grid: _Grid) -> dict[str, float]:
    """The voxel size a Cell-ACDC metadata.csv states: PhysicalSizeZ/Y/X, micrometres per voxel."""
    values = {r[0].strip(): r[1].strip() for r in rows if len(r) >= 2}
    out: dict[str, float] = {}
    for a in grid.axes:
        key = f"PhysicalSize{a.upper()}"
        try:
            v = float(values[key])
        except (KeyError, ValueError):
            v = math.nan
        if not (math.isfinite(v) and v > 0):
            raise ValueError(f"{f.url}: the metadata table has no positive number for {key!r} (it says "
                             f"{values.get(key)!r}); its rows are {sorted(values)[:LISTED]}. Leave the table out "
                             "to take the voxel size from the TIFF's own calibration")
        out[a] = v * 1e3
    for key, n in (("SizeZ", grid.shape[0] if "z" in grid.axes else 1), ("SizeY", grid.shape[-2]),
                   ("SizeX", grid.shape[-1])):
        try:
            said = float(values[key])
        except (KeyError, ValueError):
            continue                # most tables have SizeZ, a few SizeY and SizeX, some none of them
        if said != n:
            raise ValueError(f"{f.url}: the metadata table says {key} {values[key]}, but the stack {grid.f.url} "
                             f"has {n} there: the table is another position's")
    return out


def _number(row: list[str], i: int, n: int, name: str, url: str) -> float:
    try:
        v = float(row[i])
    except (IndexError, ValueError):
        v = math.nan
    if not math.isfinite(v):
        raise ValueError(f"{url}: data row {n} has no finite number in {name!r}: {[c[:20] for c in row[:12]]}")
    return v


def _spots(f: _File, header: list[str], rows: list[list[str]], grid: _Grid, ids: object,
           ) -> list[tuple[int, int, int, int]]:
    """The table's rows as (id, plane, row, column) of the grid, by id."""
    url, shown = f.url, [c[:40] for c in header[:LISTED]]
    nz, (ny, nx) = (grid.shape[0] if "z" in grid.axes else 1), grid.shape[-2:]

    def column(name: str, why: str) -> int:
        if header.count(name) != 1:
            raise ValueError(f"{url}: {why} needs exactly one {name!r} column; the table's columns are {shown}. "
                             f"{NAME} reads a SpotMAX / Cell-ACDC spot table with the lowercase columns z, y, x "
                             "(voxels of the stack, counted from 0)")
        return header.index(name)

    iy, ix = column("y", "a spot table"), column("x", "a spot table")
    iz = column("z", f"a table on a stack of {nz} planes") if nz > 1 or "z" in header else None
    iframe = header.index("frame_i") if "frame_i" in header else None
    own = [c for c in ID_COLUMNS if header.count(c) == 1]
    choices = (f"params.ids takes 'row' (the row's 1-based number among the table's data rows)"
               + "".join(f" or {c!r} (the table's own column)" for c in own)
               + f"; the table's columns are {shown}")
    if ids is None:
        ids = own[0] if own else "row"
    if ids != "row" and ids not in own:
        raise ValueError(f"{url}: params.ids {ids!r} does not fit: {choices}")
    iid = None if ids == "row" else header.index(ids)

    spots: list[tuple[int, int, int, int]] = []
    outside: list[str] = []
    frames: dict[str, int] = {}
    for n, row in enumerate(rows, 1):
        if iframe is not None:
            frame = row[iframe].strip() if iframe < len(row) else ""
            frames[frame] = frames.get(frame, 0) + 1
        y, x = _number(row, iy, n, "y", url), _number(row, ix, n, "x", url)
        z = 0.0 if iz is None else _number(row, iz, n, "z", url)
        k = n
        if iid is not None:
            v = _number(row, iid, n, ids, url)
            if v != math.floor(v) or v < 1:
                raise ValueError(f"{url}: data row {n} has {ids} {row[iid]!r}, which is not a whole number from 1 "
                                 f"and cannot be a label id; {choices}")
            k = int(v)
        # a coordinate is an index into the array, a whole number at the voxel's centre: the nearest voxel
        at = (math.floor(z + 0.5), math.floor(y + 0.5), math.floor(x + 0.5))
        if not (0 <= at[0] < nz and 0 <= at[1] < ny and 0 <= at[2] < nx):
            outside.append(f"row {n}: z {z:g}, y {y:g}, x {x:g}")
        spots.append((k, *at))
    if iframe is not None and set(frames) - {"0", "0.0"}:
        raise ValueError(f"{url}: the table's frame_i column holds "
                         f"{', '.join(f'{v!r} ({c} rows)' for v, c in sorted(frames.items())[:LISTED])}; {NAME} "
                         "places a table on one z-stack, frame 0, and does not read time-lapse positions")
    if outside:
        raise ValueError(f"{url}: {len(outside)} of {len(spots)} spots lie outside the stack's grid (z in "
                         f"[0, {nz}), y in [0, {ny}), x in [0, {nx}) after rounding; {grid.f.url}), the first: "
                         f"{'; '.join(outside[:3])}. The table is not in voxels of this stack")
    spots.sort()
    if iid is not None:
        twice = sorted({a[0] for a, b in zip(spots, spots[1:]) if a[0] == b[0]})
        if twice:
            raise ValueError(f"{url}: the {ids!r} column gives {len(twice)} ids to more than one row (the first: "
                             f"{twice[:5]}), so it does not number the spots: set params.ids to 'row' to number "
                             f"them by row; {choices}")
    return spots


class _Points:
    """The table's spots as voxels of the grid: each marks the voxel nearest its centre with its id. A voxel that
    several spots could mark keeps the nearest spot's id, the lowest on a tie."""

    access: str = "file"        # the table is read at open; a read costs no bytes

    def __init__(self, spots: list[tuple[int, int, int, int]], grid: _Grid, radius: int,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.axes, self.shape, self._radius, self.voxel_size_nm = grid.axes, grid.shape, radius, voxel_size_nm
        at = np.array(spots, np.int64).reshape(-1, 4)                       # id, plane, row, column; by id
        top = int(at[:, 0].max()) if len(at) else 0
        self.dtype = np.dtype("uint16" if top <= np.iinfo(np.uint16).max else "uint32")
        self._planes: dict[int, np.ndarray] = {int(z): at[at[:, 1] == z] for z in np.unique(at[:, 1])}
        self.n_points = len(at)
        self.n_hidden = len(at) - len(np.unique(at[:, 1:], axis=0))         # spots whose voxel a lower id holds

    def _paint(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1-1 and columns x0..x1-1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        pts, r = self._planes.get(z), self._radius
        if pts is None:
            return out
        near = ((pts[:, 2] >= y0 - r) & (pts[:, 2] < y1 + r) & (pts[:, 3] >= x0 - r) & (pts[:, 3] < x1 + r))
        pts = pts[near]
        if r == 0:
            pts = pts[::-1]                                 # assigned last to first: the lowest id stays
            out[pts[:, 2] - y0, pts[:, 3] - x0] = pts[:, 0]
            return out
        nearest = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the id's voxel
        for k, _, row, col in pts.tolist():                 # by id: on equal distance the lower id is kept
            ys = slice(max(row - r, y0) - y0, min(row + r + 1, y1) - y0)
            xs = slice(max(col - r, x0) - x0, min(col + r + 1, x1) - x0)
            yy, xx = np.ogrid[ys, xs]
            d = (yy + y0 - row) ** 2 + (xx + x0 - col) ** 2
            take = (d <= r * r) & (d < nearest[ys, xs])
            nearest[ys, xs][take] = d[take]
            out[ys, xs][take] = k
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel, picked = _picked(self.axes, self.shape, region)
        zs, ys, xs = ([np.zeros(1, np.int64)] + picked)[-3:]
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            y0, x0 = int(ys.min()), int(xs.min())
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    box = self._paint(z, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
                    out[i] = box[np.ix_(ys - y0, xs - x0)]
        if "z" not in self.axes:
            out = out[0]
        return _squeezed(out, self.axes, sel)


# ---------------------------------------------------------------------------------------------- the segmentation

class _Member:
    """One `<key>.npy` member of the `.npz`: what its header says, and where its bytes are."""

    def __init__(self, fh: BinaryIO, z: zipfile.ZipFile, info: zipfile.ZipInfo) -> None:
        self.info = info
        self.key: str = info.filename[:-len(".npy")]
        self.shape: tuple[int, ...] = ()
        self.stored: np.dtype | None = None      # the dtype as the file holds it, byte order included
        self.offset = 0                          # of the values, from the start of the member's inflated bytes
        self.position = 0                        # of the member's bytes in the .npz
        self.problem: str | None = None          # why the array cannot be read, when it cannot
        try:
            with z.open(info) as m:
                version = np.lib.format.read_magic(m)
                if version == (1, 0):
                    shape, fortran, stored = np.lib.format.read_array_header_1_0(m)
                elif version == (2, 0):
                    shape, fortran, stored = np.lib.format.read_array_header_2_0(m)
                else:
                    raise ValueError(f".npy format version {version}; 1.0 and 2.0 are read")
                self.offset = m.tell()
        except Exception as e:      # not a .npy inside, an encrypted member, a header numpy refuses
            self.problem = f"unreadable: {type(e).__name__}: {e}"
            return
        self.shape, self.stored = tuple(int(n) for n in shape), stored
        fh.seek(info.header_offset)
        local = fh.read(LOCAL_HEADER)
        if stored.hasobject or stored.fields is not None or stored.kind not in "biu":
            self.problem = (f"dtype {stored}: a segmentation is an integer or boolean array (an object array would "
                            "need pickle, which is never used)")
        elif fortran and len(self.shape) > 1:
            self.problem = "stored in Fortran order, which Cell-ACDC does not write and this snippet does not read"
        elif info.file_size - self.offset != int(np.prod(self.shape, dtype=np.int64)) * stored.itemsize:
            self.problem = (f"{info.file_size - self.offset} bytes of values, which is not its header's shape "
                            f"{list(self.shape)} of {stored}")
        elif info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            self.problem = f"zip compression method {info.compress_type}; stored and deflated members are read"
        elif len(local) != LOCAL_HEADER or local[:4] != ZIP_MAGIC:
            self.problem = "its local file header in the .npz is damaged"
        else:
            name, extra = struct.unpack("<HH", local[26:30])
            self.position = info.header_offset + LOCAL_HEADER + name + extra

    def describe(self) -> str:
        if self.stored is None:
            return f"{self.key} ({self.problem})"
        return f"{self.key} ({self.stored.newbyteorder('=')} {list(self.shape)})"


def _members(f: _File) -> list[_Member]:
    """The arrays of the `.npz`, in the order its directory lists them."""
    with f.open() as fh:
        try:
            z = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{f.url}: not an .npz archive, its zip directory cannot be read: {e}") from None
        with z:
            return [_Member(fh, z, info) for info in z.infolist()
                    if info.filename.endswith(".npy") and not info.is_dir()]


def _offers(members: list[_Member]) -> str:
    rows = [m.describe() for m in members[:LISTED]]
    more = f" and {len(members) - LISTED} more" if len(members) > LISTED else ""
    return f"the .npz holds the arrays (dtype, shape): {', '.join(rows) or 'none'}{more}"


def _chosen(f: _File, members: list[_Member], key: object) -> _Member:
    """The array `key` names; without a key, the only array of the file."""
    if key is None:
        if len(members) != 1:
            raise ValueError(f"{f.url}: params.key is required, the name of the array to read, since "
                             f"{_offers(members)}")
        return members[0]
    for m in members:
        if key in (m.key, m.info.filename):
            return m
    raise KeyError(f"{f.url}: no array {key!r}; {_offers(members)}")


class _Values:
    """The values of one member as bytes [a, b) of the array in C order. A stored member is read where it lies.
    A deflated one is inflated from the nearest point before `a` whose inflater state is kept: the start, the
    point the last read ended at, and plane boundaries passed on the way (at most MARKS, evenly spaced), so that
    reading plane after plane, or a plane read before, does not start again from the first byte."""

    def __init__(self, f: _File, m: _Member, plane: int) -> None:
        self._f, self._m = f, m
        self._deflated = m.info.compress_type == zipfile.ZIP_DEFLATED
        self._size = m.info.file_size - m.offset
        planes = max(1, self._size // plane)
        self._step = plane * -(-planes // MARKS)
        # byte of the array -> (the inflater there, compressed bytes it has taken); an entry is never changed
        self._marks: dict[int, tuple[object, int]] = {}
        self._last: tuple[int, object, int] | None = None

    def read(self, a: int, b: int) -> bytes:
        m = self._m
        with self._f.open() as fh:
            if not self._deflated:
                fh.seek(m.position + m.offset + a)
                data = _exactly(fh, b - a)
            else:
                data = self._inflated(fh, a, b)
        if len(data) != b - a:
            raise ValueError(f"{self._f.url}: array {m.key!r} ends before its header's shape {list(m.shape)} of "
                             f"{m.stored} is complete")
        return data

    def _inflated(self, fh: BinaryIO, a: int, b: int) -> bytes:
        m, step = self._m, self._step
        a, b = a + m.offset, b + m.offset           # as bytes of the member: its .npy header comes first
        at, taken, d = 0, 0, zlib.decompressobj(-zlib.MAX_WBITS)
        marks = [k for k in self._marks if k <= a]
        if marks:
            at = max(marks)
            d, taken = self._marks[at][0].copy(), self._marks[at][1]
        last = self._last
        if last is not None and at <= last[0] <= a:
            at, d, taken = last[0], last[1].copy(), last[2]
        parts: list[bytes] = []
        while at < b:
            stop = min(b if at >= a else a, (at // step + 1) * step, at + PIECE)
            fh.seek(m.position + taken)
            fed = fh.read(min(FEED, m.info.compress_size - taken))
            got = d.decompress(fed, stop - at)
            taken += len(fed) - len(d.unconsumed_tail)
            if not got and (not fed or d.eof):
                break                               # the member ends early: the caller reports it
            if at >= a:
                parts.append(got)
            at += len(got)
            if at % step == 0 and at not in self._marks:
                self._marks[at] = (d.copy(), taken)
        self._last = (at, d, taken)                 # this inflater is not used again here: a later read copies it
        return b"".join(parts)


class _Mask:
    """The segmentation on the stack's grid: a (z, y, x) array as stored, a (y, x) array at every z."""

    def __init__(self, f: _File, m: _Member, grid: _Grid, voxel_size_nm: dict[str, float] | None) -> None:
        self._f, self._m = f, m
        self.axes, self.shape, self.voxel_size_nm = grid.axes, grid.shape, voxel_size_nm
        self.dtype = np.dtype(m.stored).newbyteorder("=")
        self.every_z = len(m.shape) == 2 and "z" in grid.axes       # one plane, presented at every z
        ny, nx = self.shape[-2:]
        self._values = _Values(f, m, ny * nx * m.stored.itemsize)
        deflated = m.info.compress_type == zipfile.ZIP_DEFLATED
        self.access = "file" if f.staged else "plane" if deflated else "chunk"
        self._kept: tuple[int, int, int, np.ndarray] | None = None  # plane, lo, hi and those rows, read last

    def _rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of plane k of the stored array."""
        kept = self._kept
        if kept is not None and kept[0] == k and kept[1] <= lo and hi <= kept[2]:
            return kept[3][lo - kept[1]:hi - kept[1]]
        ny, nx = self.shape[-2:]
        row = nx * self._m.stored.itemsize
        data = self._values.read(k * ny * row + lo * row, k * ny * row + hi * row)
        rows = np.frombuffer(data, self._m.stored).reshape(hi - lo, nx).astype(self.dtype, copy=False)
        self._kept = (k, lo, hi, rows)
        return rows

    def read(self, region: dict[str, Index]) -> np.ndarray:
        sel, picked = _picked(self.axes, self.shape, region)
        zs, ys, xs = ([np.zeros(1, np.int64)] + picked)[-3:]
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            lo, hi = int(ys.min()), int(ys.max()) + 1
            if len(self._m.shape) == 2:
                out[:] = self._rows(0, lo, hi)[np.ix_(ys - lo, xs)]
            else:
                for i in np.argsort(zs, kind="stable").tolist():        # upwards, as the inflater runs
                    out[i] = self._rows(int(zs[i]), lo, hi)[np.ix_(ys - lo, xs)]
        if "z" not in self.axes:
            out = out[0]
        return _squeezed(out, self.axes, sel)


def _mask(f: _File, grid: _Grid, key: object, voxel_size_nm: dict[str, float] | None) -> _Mask:
    members = _members(f)
    m = _chosen(f, members, key)
    if m.problem is not None:
        raise ValueError(f"{f.url}: array {m.key!r} is not read: {m.problem}; {_offers(members)}")
    ny, nx = grid.shape[-2:]
    fits = [(ny, nx)] + ([grid.shape] if "z" in grid.axes else [])
    if m.shape not in fits:
        raise ValueError(f"{f.url}: array {m.key!r} has shape {list(m.shape)}, which is not the stack's "
                         f"{' or '.join(str(list(s)) for s in fits)} ({grid.axes} {list(grid.shape)}, "
                         f"{grid.f.url}): a (y, x) mask is presented at every z, a (z, y, x) one as stored, and "
                         f"neither a time-lapse segmentation (frames first) nor another position's is read; "
                         f"{_offers(members)}")
    return _Mask(f, m, grid, voxel_size_nm)


# ---------------------------------------------------------------------------------------------- open

def open_array(src: Source, io: IO) -> Array:
    radius, ids, key = src.params.get("radius"), src.params.get("ids"), src.params.get("key")
    urls = [u for url in src.urls for u in io.expand(url)]
    files = [_File(io, u) for u in urls]
    tables: list[tuple[_File, list[str], list[list[str]]]] = []
    metas: list[tuple[_File, list[list[str]]]] = []
    for f in files:
        if f.kind == "text":
            header, rows = _table(f, "a spot table or a metadata.csv")
            if header[:2] == META_HEADER:
                metas.append((f, rows))
                f.kind = "metadata"
            else:
                tables.append((f, header, rows))
                f.kind = "table"
    tiffs = [f for f in files if f.kind == "tiff"]
    masks = [f for f in files if f.kind == "npz"]
    odd = [f for f in files if f.kind in ("empty", "npy", "html")]
    if len(tiffs) != 1 or len(tables) + len(masks) > 1 or len(metas) > 1 or odd:
        found = "; ".join(f"{f.url}: " + {"empty": "0 bytes, an empty file", "npy": "a bare .npy, not an .npz",
                                           "html": "an HTML page, not a file: the server has a directory or an "
                                                   "error page at this url",
                                           "tiff": "TIFF", "npz": ".npz", "table": "text table",
                                           "metadata": "metadata.csv"}[f.kind] for f in files[:LISTED])
        empty = [f.url for f in files if f.kind == "empty"]
        raise ValueError(
            (f"{', '.join(empty[:5])}: the file is 0 bytes, an empty placeholder in the deposit and not a stack; "
             "bind another channel's file. " if empty else "")
            + f"{NAME} takes exactly one TIFF z-stack; with it at most one annotation of that stack, a spot table "
            "(*_gt_manual.csv) or a segmentation (*_segm.npz), each annotation being its own array; and at most "
            f"one metadata.csv. The urls name {len(files)} file(s): {found or 'none'}"
            + (f" and {len(files) - LISTED} more" if len(files) > LISTED else ""))

    grid = _Grid(tiffs[0])
    keep = False                                    # the stack keeps the TIFF open; a label needed its header only
    try:
        voxel_size = _metadata(metas[0][0], metas[0][1], grid) if metas else grid.voxel_size_nm
        if not tables and (radius is not None or ids is not None):
            raise ValueError("params.radius and params.ids are for a spot table; the urls name none")
        if not masks and key is not None:
            raise ValueError("params.key is for a segmentation .npz; the urls name none")
        if not tables and not masks:
            stack = _Stack(grid, voxel_size)
            keep = True
            return stack
        if masks:
            if key is not None and not isinstance(key, str):
                raise ValueError(f"params.key must be an array's name, got {key!r}")
            return _mask(masks[0], grid, key, voxel_size)
        radius = 0 if radius is None else radius
        if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
            raise ValueError(f"params.radius must be a whole number of pixels, 0..{RADIUS_MAX}, got {radius!r}")
        f, header, rows = tables[0]
        return _Points(_spots(f, header, rows, grid, ids), grid, radius, voxel_size)
    finally:
        if not keep:
            grid.close()
