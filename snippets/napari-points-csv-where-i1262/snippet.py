"""A label only: the rows of one napari points table (CSV) that `params.where` keeps, marked on the grid of the
volume they annotate, as a `zyx` label.

A napari points table is comma-separated text whose first line names the columns: one `axis-<k>` per dimension
and, in some, further columns that say what kind of row a row is:

    annotator,axis-0,axis-1,axis-2
    consensus,10.0,1354.8049996529608,1100.4423713756478
    03,10.0,1888.7930908203125,1101.2664794921875

`where` chooses rows by the text of such a column (`{annotator: consensus}`). A table that has such columns is
not read without it: the open raises with every column's values and their row counts. Each kept row marks one
voxel (or, with `radius`, a ball) with its 1-based number among the kept rows; every other voxel is 0. Which
voxel a coordinate names is `params.voxel`, `floor` or `round`, which no table states and the binding gives.

`urls` are exactly two, in either order: the table and the grid. The grid is a multi-page TIFF stack (told by its
first bytes; `axis-0`, `axis-1`, `axis-2` are page, row, column) or the `.zarray` of a Zarr v2 array in a zip
(told by its name; `axis-<k>` is dimension k as stored). Only the grid's header is read, never a pixel. A zip
member that is deflated is not staged: the zip is read by range and the member inflated from its start, a table
whole, a TIFF as far as its first IFD, which in an ImageJ stack also says how many pages follow.
"""
import csv
import json
import math
import struct
import zlib
from io import StringIO
from typing import Any, BinaryIO
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "napari-points-csv-where-i1262"
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
PAGE_AXES = "ZQIT"              # tifffile's letters for the axis that counts the pages of a grey stack
NM: dict[str, float] = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,
                        "micron": 1e3, "micrometer": 1e3, "mm": 1e6}      # ImageJ units with a length in nm
TABLE_MAX = 64 << 20            # a row is 40 to 70 bytes; more than this is not one volume's points
JSON_MAX = 4 << 20              # a .zarray is a few hundred bytes
HEAD = 1 << 20                  # bytes of a deflated TIFF member that are inflated to find its first IFD
FEED = 1 << 16                  # compressed bytes handed to the inflater at a time
RADIUS_MAX = 512
LISTED = 40                     # names or values that an error lists at most
SHOWN = 10                      # points outside the grid that an error shows at most
AXES = ("axis-0", "axis-1", "axis-2")
VOXELS = ("floor", "round")
EXPECTED = ("this snippet reads a napari points table: comma-separated text whose first line names the columns, "
            "'axis-0', 'axis-1' and 'axis-2' among them (a point's position along the three dimensions of the "
            "volume it annotates, in voxels), and one point per line after it")
URLS = ("urls are exactly two, in either order: one napari points table (CSV) and the grid its points are marked "
        "on, which is the multi-page TIFF stack the paired raw reads or <zip url>::<array dir>/.zarray of the Zarr "
        "v2 array the paired raw reads")
VOXEL = ("params.voxel says which voxel a coordinate c names, on every axis: 'round' is voxel floor(c + 0.5) (a "
         "whole number is a voxel's centre, napari's data coordinates: points placed by hand in napari, whose "
         "plane coordinate is a whole number) and 'floor' is voxel floor(c) (voxel i spans i to i + 1 and its "
         "centre is at i + 0.5: coordinates that run from 0.5 to size - 0.5 and gather at .5)")
Index = int | slice


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f", … ({len(names)} in all)" if len(names) > LISTED else "") or "none"


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member) or (url, None), "::" being looked for in the path, as io does."""
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _is_zarray(url: str) -> bool:
    """Whether a url names a `.zarray`: the grid of the Zarr form. The table is the other url."""
    path = _split(url)[1] or url.partition("?")[0]
    return path.rstrip("/").rpartition("/")[2] == ".zarray"


class _File:
    """The start of one file, and more of it when asked: by range where the host and the container allow it, and
    for a deflated zip member by inflating it from its start out of the zip, which is read by range."""

    def __init__(self, io: IO, url: str) -> None:
        self.url, self._io = url, io
        self._fh: BinaryIO | None = None        # a file read by range (or staged: a host without ranges)
        self._inflater: Any = None              # else the member's inflater, and where it stands in the zip
        self._got = b""
        zip_url, member = _split(url)
        if member is not None:
            names = io.list(zip_url)
            if member not in names:
                folder = member.rpartition("/")[0]
                near = [n for n in names if n.rpartition("/")[0] == folder and not n.endswith("/")]
                arrays = [n for n in names if n == ".zarray" or n.endswith("/.zarray")]
                offered = (f"its Zarr v2 arrays are: {_some(arrays)}" if _is_zarray(url) and arrays else
                           f"the members of {folder + '/' if folder else 'its top folder'} are: {_some(near)}"
                           if near else f"it has {len(names)} members, the first: {_some(names[:LISTED])}")
                raise FileNotFoundError(f"{url}: the zip has no member {member!r}; {offered}")
        try:
            self._fh = io.open(url)
        except NeedsFetch:
            if member is None:                  # a server without Range: the whole file, staged
                self._fh = io.fetch(url).open("rb")
        if self._fh is not None:
            self.size = self._fh.seek(0, 2)
            return
        self._zip = io.open(zip_url)
        with ZipFile(self._zip) as z:           # the directory, from the zip's tail; the file stays open
            info = z.getinfo(member)
        if info.flag_bits & 1 or info.compress_type != 8:
            raise ValueError(f"{url}: the member is {'encrypted' if info.flag_bits & 1 else 'compressed'} (zip "
                             f"method {info.compress_type}); this snippet inflates Deflate (8) members and reads "
                             "stored ones (0)")
        self._zip.seek(info.header_offset)
        head = self._zip.read(30)
        if len(head) != 30 or head[:4] != b"PK\x03\x04":
            raise ValueError(f"{url}: no local file header at byte {info.header_offset} of the zip")
        name, extra = struct.unpack("<2H", head[26:30])
        self._at, self._left = info.header_offset + 30 + name + extra, info.compress_size
        self.size, self._crc = info.file_size, info.CRC
        self._inflater = zlib.decompressobj(-15)

    def start(self, n: int) -> bytes:
        """The file's first n bytes, or all of it where it is shorter."""
        if self._fh is not None:
            self._fh.seek(0)
            return self._fh.read(n)
        want = min(n, self.size)
        while len(self._got) < want:
            data = self._inflater.unconsumed_tail
            if not data and self._left:
                self._zip.seek(self._at)
                data = self._zip.read(min(FEED, self._left))
                self._at, self._left = self._at + len(data), self._left - len(data)
            part = self._inflater.decompress(data, want - len(self._got)) if data else b""
            if not part and not self._inflater.unconsumed_tail and (self._inflater.eof or not self._left):
                raise ValueError(f"{self.url}: the member's Deflate stream ends at byte {len(self._got)} of the "
                                 f"{self.size} its zip entry gives")
            self._got += part
        if want == self.size and zlib.crc32(self._got) != self._crc:
            raise ValueError(f"{self.url}: the inflated member does not have the CRC its zip entry gives")
        return self._got[:want]

    def whole(self) -> BinaryIO:
        """The file itself: as it is read by range, or, a deflated member, staged."""
        if self._fh is None:
            self._fh = self._io.fetch(self.url).open("rb")
        self._fh.seek(0)
        return self._fh


def _refused(url: str, found: str) -> ValueError:
    return ValueError(f"{url}: the TIFF {found}; the points of a table with axis-0, axis-1, axis-2 are marked on "
                      "one grey stack with a page per plane (tifffile axes ZYX, QYX, IYX or TYX, two pages or "
                      "more), not on a single page, channels, RGB samples or a stack with both slices and frames")


def _length(unit: object, y: tuple[int, int], x: tuple[int, int], spacing: object) -> dict[str, float] | None:
    """What an ImageJ header states, as the catalog's TIFF readers report it for the raw: its unit with the
    X/YResolution tags (pixels per unit) for y and x and `spacing` for z. None without a unit of length."""
    if not isinstance(unit, str) or unit not in NM:
        return None
    out = {a: den / num * NM[unit] for a, (num, den) in (("y", y), ("x", x)) if num and den}
    try:
        step = float(spacing or 0)              # type: ignore[arg-type]
    except (TypeError, ValueError):
        step = 0.0
    if math.isfinite(step) and step > 0:
        out["z"] = step * NM[unit]
    return out or None


def _imagej_head(head: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None] | None:
    """The grid of an ImageJ stack from the start of its file: ImageJ's description in the first IFD gives the
    number of pages (`images=`), so no later IFD is needed. None where the start does not hold all of that (a
    TIFF that is not ImageJ's, a first IFD further in): the caller then reads the file itself."""
    order = {b"II": "<", b"MM": ">"}[head[:2]]
    big = struct.unpack(order + "H", head[2:4])[0] == 43
    count, entry, word = ("Q", 20, "Q") if big else ("H", 12, "I")
    at = struct.unpack(order + word, head[8:16] if big else head[4:8])[0]
    if at + struct.calcsize(count) > len(head):
        return None
    n = struct.unpack(order + count, head[at:at + struct.calcsize(count)])[0]
    at += struct.calcsize(count)
    if n > 4096 or at + n * entry > len(head):
        return None
    tags: dict[int, Any] = {}
    for i in range(n):
        e = head[at + i * entry:at + (i + 1) * entry]
        tag, kind = struct.unpack(order + "HH", e[:4])
        number = struct.unpack(order + word, e[4:4 + len(e[4:]) // 2])[0]
        value = e[4 + len(e[4:]) // 2:]
        if kind in (3, 4) and number == 1:                          # SHORT, LONG
            tags[tag] = struct.unpack(order + ("H" if kind == 3 else "I"), value[:2 if kind == 3 else 4])[0]
        elif kind in (2, 5):                                        # ASCII, RATIONAL: kept where the value says
            size = number if kind == 2 else 8 * number
            where = struct.unpack(order + word, value)[0]
            data = value[:size] if size <= len(value) else head[where:where + size]
            if len(data) != size:
                return None
            tags[tag] = data if kind == 2 else struct.unpack(order + "II", data[:8])
    text = tags.get(270, b"")
    if not isinstance(text, bytes) or not text.startswith(b"ImageJ=") or 256 not in tags or 257 not in tags:
        return None
    said = dict(line.split("=", 1) for line in text.rstrip(b"\0").decode("latin-1").splitlines() if "=" in line)
    try:
        images, channels, slices, frames = (int(said.get(k, 1)) for k in ("images", "channels", "slices", "frames"))
    except ValueError:
        return None
    if tags.get(277, 1) != 1 or tags.get(262, 1) == 2 or channels != 1 or images < 2 or min(slices, frames) != 1:
        raise _refused(url, f"is an ImageJ file of {tags[257]} x {tags[256]} pixels with "
                            f"{tags.get(277, 1)} sample(s) per pixel (ImageJ: images={images}, "
                            f"channels={channels}, slices={slices}, frames={frames})")
    voxel = _length(said.get("unit"), tags.get(283, (0, 0)), tags.get(282, (0, 0)), said.get("spacing"))
    return (images, int(tags[257]), int(tags[256])), voxel


def _tiff_grid(tif: tifffile.TiffFile, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """(pages, height, width) of the TIFF's first series and the voxel size its header states; no pixel is read.
    The series must be one grey stack with a page per plane, once size-1 axes other than y and x are dropped."""
    s = tif.series[0]
    keep = [i for i, (a, n) in enumerate(zip(s.axes, s.shape)) if n > 1 or a in "YX"]
    axes, shape = "".join(s.axes[i] for i in keep), tuple(int(s.shape[i]) for i in keep)
    meta = (tif.imagej_metadata if tif.is_imagej else None) or {}
    if not (len(axes) == 3 and axes[0] in PAGE_AXES and axes[1:] == "YX"):
        said = ", ".join(f"{k}={meta[k]}" for k in ("images", "channels", "slices", "frames") if k in meta)
        raise _refused(url, f"has {len(tif.series)} series, the first with tifffile axes {s.axes!r} "
                            f"{tuple(s.shape)} {s.dtype}" + (f" (ImageJ: {said})" if said else ""))
    tags = tif.pages[0].tags
    y, x = (tags[t].value if t in tags else (0, 0) for t in ("YResolution", "XResolution"))
    return (shape[0], shape[1], shape[2]), _length(meta.get("unit"), y, x, meta.get("spacing"))


def _zarr_grid(data: bytes, url: str, axes: object) -> tuple[int, int, int]:
    """The z, y, x sizes of a Zarr v2 array from its .zarray; `axes` names its dimensions in stored order."""
    try:
        meta = json.loads(data) if len(data) <= JSON_MAX else None
    except ValueError:
        meta = None
    if not isinstance(meta, dict):
        raise ValueError(f"{url} is not a JSON object: starts {data[:16]!r}")
    if meta.get("zarr_format") != 2:
        raise ValueError(f"{url}: zarr_format {meta.get('zarr_format')!r}, this snippet reads the .zarray of a "
                         "Zarr v2 array")
    shape = meta.get("shape")
    if not (isinstance(shape, list) and len(shape) == 3
            and all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in shape)):
        raise ValueError(f"{url}: the array's shape is {shape!r}; the points of a table with axis-0, axis-1, "
                         "axis-2 are marked on an array of exactly three dimensions, z, y and x")
    axes = "zyx" if axes is None else axes
    if not isinstance(axes, str) or sorted(axes) != sorted("zyx"):
        raise ValueError(f"{url}: params.axes {axes!r} is not the three letters z, y, x in the order the array "
                         f"{shape} stores its dimensions (default zyx: a plain Zarr v2 array names no axes, so "
                         "the order comes from the dataset's documentation)")
    return shape[axes.index("z")], shape[axes.index("y")], shape[axes.index("x")]


def _coordinate(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class _Table:
    """Every row of one table: its three coordinates in the table's column order (axis-0, axis-1, axis-2), the
    line it is on, and the text of its other columns."""

    def __init__(self, data: bytes, url: str) -> None:
        if len(data) > TABLE_MAX:
            raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a table of one volume's points; {EXPECTED}")
        try:
            text = data.decode("utf-8-sig")
            if "\x00" in text:
                raise UnicodeError("NUL bytes: a binary file")
        except UnicodeError:
            raise ValueError(f"{url}: not text: starts {data[:16]!r}; {EXPECTED}") from None
        header: list[str] | None = None
        where: list[int] = []                   # the header's positions of axis-0, axis-1, axis-2
        coords: list[list[float]] = []
        lines: list[int] = []
        cells_of: list[list[str]] = []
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
                columns = f"its columns are: {_some([repr(c[:40]) for c in cells])}"
                missing = [a for a in AXES if cells.count(a) != 1]
                if missing:
                    raise ValueError(f"{url} line {number}: the first line does not name exactly one column "
                                     f"{' and '.join(repr(a) for a in missing)}; {columns}. {EXPECTED}")
                more = sorted({c for c in cells if c.startswith("axis-") and c[5:].isdigit()} - set(AXES))
                if more:
                    raise ValueError(f"{url} line {number}: the table also has the column(s) {', '.join(more)}: "
                                     f"its points have {3 + len(more)} dimensions, and this snippet marks points "
                                     f"of three on a z, y, x grid; {columns}")
                where = [cells.index(a) for a in AXES]
                continue
            at = [_coordinate(cells[k]) if k < len(cells) else None for k in where]
            if len(cells) != len(header):
                found = f"it has {len(cells)} cells and the first line names {len(header)} columns"
            elif None in at:
                found = f"its axis-0, axis-1, axis-2 {[cells[k][:24] for k in where]} are not three finite numbers"
            else:
                coords.append([float(v) for v in at if v is not None])
                lines.append(number)
                cells_of.append(cells)
                continue
            raise ValueError(f"{url} line {number}: {','.join(cells)[:120]!r}: {found}; {EXPECTED}")
        if header is None:
            raise ValueError(f"{url}: no lines, so no column names; {EXPECTED}")
        self.url, self.header = url, header
        self.coords = np.array(coords, np.float64).reshape(-1, 3)
        self.lines = np.array(lines, np.int64)
        self._cells = cells_of
        # The columns that say something about a row besides where it is: not an axis, and not napari's `index`
        # (the row's own number, different in every row).
        self.kinds = [c for c in dict.fromkeys(header) if c not in AXES and c != "index"]

    def values(self, column: str) -> dict[str, int]:
        """The texts the column holds, each with the number of rows that have it, in order of first appearance."""
        k, counts = self.header.index(column), {}
        for cells in self._cells:
            counts[cells[k]] = counts.get(cells[k], 0) + 1
        return counts

    def offers(self, column: str) -> str:
        counts = self.values(column)
        return f"{column!r}: " + _some([f"{v!r} in {n} row(s)" for v, n in counts.items()])

    def keep(self, where: dict[str, list[str]]) -> np.ndarray:
        """The rows (0-based, in the table's order) whose cell in every column of `where` is one of its values."""
        kept = np.ones(len(self._cells), bool)
        for column, wanted in where.items():
            k = self.header.index(column)
            kept &= np.array([cells[k] in wanted for cells in self._cells], bool)
        return np.flatnonzero(kept)


def _where(param: object, table: _Table) -> dict[str, list[str]]:
    """params.where against the table's columns, as {column: [texts]}; every refusal says what the table has."""
    kinds = "; ".join(table.offers(c) for c in table.kinds[:LISTED])
    form = ("params.where is {column: value} or {column: [values]}, e.g. {annotator: consensus}: only the rows "
            "whose cell in each named column is the value (one of the values), compared as text, are marked; {} "
            "marks every row")
    if param is None:
        if not table.kinds or not len(table.lines):
            return {}
        raise ValueError(f"{table.url}: besides its coordinates the table has the column(s) {kinds}. Such a column "
                         f"says what kind of row a row is, so the {len(table.lines)} rows are not all marked "
                         f"without a say: set params.where. {form}")
    if not isinstance(param, dict):
        raise ValueError(f"{form}; got {param!r}. The columns of {table.url}: {_some([repr(c) for c in table.header])}")
    out: dict[str, list[str]] = {}
    for column, wanted in param.items():
        if not isinstance(column, str) or table.header.count(column) != 1:
            raise ValueError(f"{table.url}: params.where names the column {column!r}, and the table's columns are "
                             f"{_some([repr(c) for c in table.header])}" + (f" ({kinds})" if kinds else "") + f". {form}")
        values = wanted if isinstance(wanted, list) else [wanted]
        if not values or any(isinstance(v, bool) or not isinstance(v, (str, int, float)) for v in values):
            raise ValueError(f"{form}, with text or numbers as values; got {column!r}: {wanted!r}. The table has "
                             f"{table.offers(column)}")
        texts = [v.strip() if isinstance(v, str) else str(v) for v in values]
        have = table.values(column)
        absent = [repr(v) for v, t in zip(values, texts) if t not in have]
        if absent and len(table.lines):         # a table without rows is an all-background label
            raise ValueError(f"{table.url}: no row has {' or '.join(absent)} in the column {column!r} "
                             f"(params.where); the column holds {table.offers(column)}. Values are compared as "
                             "text: one that YAML reads as a number (01, 1.0) must be quoted to stay as written")
        out[column] = texts
    return out


class _Points:
    """A zyx label: each kept row's number at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the table is read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel_size: dict[str, float] | None, at: np.ndarray,
                 radius: int, n_rows: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel_size
        self.dtype: np.dtype = np.dtype("uint16" if len(at) <= np.iinfo(np.uint16).max else "uint32")
        self._z, self._y, self._x = (at[:, k] for k in range(3))
        self._radius = radius
        self.n_points = len(at)                 # rows marked: those params.where keeps
        self.n_rows = n_rows                    # rows of the table

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxel centres, and the earlier row of two equally near: each voxel is decided
        alone, so a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        if r == 0:                              # one voxel each, and no two points share one (checked at open)
            out[self._y[near] - y0, self._x[near] - x0] = near + 1
            return out
        best = np.full(out.shape, r * r + 1, np.int64)                   # squared distance to the voxel's point
        for i in near.tolist():                                          # in row order: the earlier row keeps a tie
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            ya, yb = max(yc - r, y0), min(yc + r + 1, y1)
            xa, xb = max(xc - r, x0), min(xc + r + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = d < best[ys, xs]
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = i + 1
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


def _outside(at: np.ndarray, shape: tuple[int, int, int]) -> np.ndarray:
    return np.any((at < 0) | (at >= np.array(shape)), axis=1)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    radius = p.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if p.get("voxel") is not None and p["voxel"] not in VOXELS:
        raise ValueError(f"params.voxel must be 'floor' or 'round', got {p['voxel']!r}. {VOXEL}")
    if len(src.urls) != 2:
        raise ValueError(f"{NAME}: {URLS}; got {len(src.urls)} url(s): {', '.join(src.urls) or 'none'}")

    grids: list[tuple[tuple[int, int, int], dict[str, float] | None, str, str]] = []
    tables: list[_Table] = []
    starts: list[str] = []
    for url in src.urls:
        file = _File(io, url)
        if _is_zarray(url):
            starts.append(f"{url} is a .zarray")
            grids.append((_zarr_grid(file.start(JSON_MAX + 1), url, p.get("axes")), None, url, "zarr"))
            continue
        magic = file.start(4)
        starts.append(f"{url} starts {magic!r}")
        if magic not in TIFF_MAGIC:
            tables.append(_Table(file.start(TABLE_MAX + 1), url))
            continue
        found = _imagej_head(file.start(HEAD), url)
        if found is None:                       # not an ImageJ stack: the file's own IFDs, through tifffile
            with tifffile.TiffFile(file.whole()) as tif:
                found = _tiff_grid(tif, url)
        grids.append((found[0], found[1], url, "tiff"))
    if len(grids) != 1 or len(tables) != 1:
        raise ValueError(f"{NAME}: {URLS}; got {len(grids)} grid(s) and {len(tables)} other file(s): "
                         f"{'; '.join(starts)}")
    shape, voxel_size, grid_url, kind = grids[0]
    table = tables[0]
    if "axes" in p and kind != "zarr":
        raise ValueError(f"{NAME}: params.axes names the stored order of a Zarr array's dimensions, and the grid "
                         f"{grid_url} is a TIFF stack, whose pages are z and whose rows and columns are y and x")
    order = [(p.get("axes") or "zyx").index(a) for a in "zyx"]    # the table's column of z, of y and of x
    names = [f"{AXES[k]} ({a})" for k, a in zip(order, "zyx")]

    kept = table.keep(_where(p.get("where"), table))
    coord, line, n_rows = table.coords[kept][:, order], table.lines[kept], len(table.lines)
    of = f"the {len(kept)} rows kept of the {n_rows}" if len(kept) != n_rows else f"the {n_rows} rows"

    def row(i: int) -> str:
        return f"line {int(line[i])} (kept row {i + 1}: " + ", ".join(
            f"{n} {v:g}" for n, v in zip(names, coord[i].tolist())) + ")"

    floor, rounded = np.floor(coord), np.floor(coord + 0.5)
    if p.get("voxel") is None:
        frac = coord - floor
        signs = "; ".join(f"{n}: {int((frac[:, k] == 0).sum())} whole, {int((np.abs(frac[:, k] - 0.5) < 0.01).sum())}"
                          f" within 0.01 of .5, from {coord[:, k].min():g} to {coord[:, k].max():g} in a grid of "
                          f"{shape[k]}" for k, n in enumerate(names)) if len(kept) else "no rows"
        raise ValueError(f"{NAME}: params.voxel is required: 'floor' or 'round'. {VOXEL}. No table states it. Of "
                         f"{of} of {table.url}: {signs}; {int(_outside(floor, shape).sum())} lie outside the grid "
                         f"with 'floor' and {int(_outside(rounded, shape).sum())} with 'round'")
    at = floor if p["voxel"] == "floor" else rounded
    out = np.flatnonzero(_outside(at, shape))
    if out.size:
        lo = 0.0 if p["voxel"] == "floor" else -0.5
        shown = "; ".join(row(int(i)) for i in out[:SHOWN]) + (" …" if out.size > SHOWN else "")
        spans = ", ".join(f"{n} {lo:g} to {size + lo:g}" for n, size in zip(names, shape))
        found = ", ".join(f"{n} {coord[:, k].min():g} to {coord[:, k].max():g}" for k, n in enumerate(names))
        other = floor if p["voxel"] == "round" else rounded
        raise ValueError(f"{out.size} of {of} of {table.url} lie outside the grid of {grid_url} (zyx {list(shape)}) "
                         f"with params.voxel {p['voxel']!r}: {shown}. The grid covers {spans} (below the upper "
                         f"end), and the points run {found}. With the other params.voxel "
                         f"{int(_outside(other, shape).sum())} lie outside. A point outside the grid is refused, "
                         "not dropped: the table does not annotate this volume, its coordinates are not z, y, x "
                         "in voxels of it, or params.voxel is not the table's convention")
    at = at.astype(np.int64)
    flat = (at[:, 0] * shape[1] + at[:, 1]) * shape[2] + at[:, 2]
    ranked = np.argsort(flat, kind="stable")
    same = np.flatnonzero(flat[ranked][1:] == flat[ranked][:-1])
    if same.size:
        a, b = int(ranked[same[0]]), int(ranked[same[0] + 1])
        raise ValueError(f"{same.size} point(s) of {table.url} fall in the voxel of an earlier one with "
                         f"params.voxel {p['voxel']!r}, the first at zyx {at[a].tolist()}: {row(a)} and {row(b)}; "
                         "a voxel holds one row number, so one of them would be lost")
    return _Points(shape, voxel_size, at, radius, n_rows)
