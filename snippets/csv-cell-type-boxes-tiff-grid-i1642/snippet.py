"""The boxes of one image's CSV table, filled on the pixel grid of that image: a yx label of cell boxes.

Such a dataset is a set of images, each a TIFF of its own height and width at a plain URL, and beside each image
a table of the cells marked on it (Zenodo 7500843: `HNSCC_08.tif` and `HNSCC_08.csv`, and for the regions that
several pathologists annotated `HNSCC_28_raterA.csv`, `_raterB`, `_raterC` and `_consensus`):

    Cell Type,XMin,YMin,XMax,YMax
    Other cell,65.0,0.0,103.0,9.0
    CD3+ immune cell,911.0,0.0,944.0,21.0

A row is one cell: its class as text and the four edges of its box in pixels of the image, x across and y down.
The table names no image and states no image size, so one array is one table with its image:

- the urls are the table and the image, in either order (the image is the one that starts as a TIFF does);
- the image is asked for the height and width of level 0 of its series 0, the page tiff-tiled-http reads; no
  pixel is decoded;
- a box is the pixels [YMin, YMax) x [XMin, XMax): the numbers are edges, so a box that ends at the image's
  right edge has XMax = width. Every box must lie within the grid;
- `boxes: semantic` fills a box with the 1-based position of its class in `classes`, `boxes: instance` with the
  1-based number of its row; 0 is background, and where boxes overlap the smaller one is on top.

`open_array` reads the table whole (25 to 100 kB here) and the image's header and first IFDs; `read` touches no
file and paints the boxes that the region touches.
"""
import csv
import math
import struct
from collections import Counter
from io import StringIO
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-cell-type-boxes-tiff-grid-i1642"
URLS = (f"{NAME} takes two urls: the CSV table of the boxes of one image (header {{class}},XMin,YMin,XMax,YMax), "
        "and that image, a TIFF, of which only the header is read")
CLASS_COLUMN = "Cell Type"
EDGES = ("xmin", "ymin", "xmax", "ymax")    # the headers of the four edges, compared without case, spaces, _ and -
MODES = ("instance", "semantic")
LISTED = 40                     # columns, values or rows named in an error
VALUES_SHOWN = 12               # a column with at most this many distinct values is listed with all of them
MAX_TABLE = 64 << 20            # bytes; a longer file is not the table of one image
MAX_CLASSES = 255               # semantic ids are uint8, and 0 is background
MAX_ROWS = int(np.iinfo(np.uint32).max)
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")       # classic and BigTIFF, either byte order
BINARY_MAGIC = (b"\x89HDF", b"PK\x03\x04", b"MATLAB ", b"\x89PNG", b"\x1f\x8b", b"\xff\xd8\xff")
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}          # as tiff-tiled-http reads the OME units
Region = dict[str, int | slice]


class _Boxes:
    """The label: yx on the image's grid. A pixel holds the value of the smallest box that covers it (boxes are
    painted largest first, the later row of two of one area last); 0 where none does."""

    def __init__(self, height: int, width: int, boxes: np.ndarray, values: np.ndarray, dtype: np.dtype,
                 voxel_size_nm: dict[str, float] | None, classes: list[str] | None) -> None:
        self.axes: str = "yx"
        self.shape: tuple[int, ...] = (height, width)
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self.access: str = "chunk"              # a region costs no bytes: the boxes are in memory after open
        self.classes = classes                  # for a test or a debugging round: the class of id k is classes[k - 1]
        area = (boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])
        order = np.argsort(-area, kind="stable")
        self._boxes, self._values = boxes[order], values[order]     # rows of y0, x0, y1, x1 (ends exclusive)

    def _paint(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of the label, from the boxes that reach into them."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b = self._boxes
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            by0, bx0, by1, bx1 = (int(v) for v in b[k])
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = self._values[k]
        return out

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(rows), len(cols)), self.dtype)
        if out.size:
            y0, x0 = int(rows.min()), int(cols.min())
            out = self._paint(y0, int(rows.max()) + 1, x0, int(cols.max()) + 1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


# ---- the table ------------------------------------------------------------------------------------------------

def _more(items: list[str], limit: int = LISTED) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _holds(values: list[str]) -> str:
    """The distinct values of a column, each with its number of rows, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)])


def _key(header: str) -> str:
    """A header as the edge columns are found by it: 'XMin', 'xmin', 'X_Min' and 'x min' are one."""
    return "".join(ch for ch in header.lower() if ch not in " _-")


class _Table:
    """A comma-separated text table whose first row names the columns. Empty lines are not rows."""

    def __init__(self, data: bytes, url: str) -> None:
        self.url = url
        if data.startswith(BINARY_MAGIC + TIFF_MAGIC) or b"\0" in data[:4096]:
            raise ValueError(f"{url} is not a text table (its first bytes are {data[:8]!r}). {URLS}")
        try:
            text = data.decode("utf-8-sig")         # a byte order mark is not part of the first header
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        header: list[str] | None = None
        self.rows: list[list[str]] = []
        self.lines: list[int] = []                  # the line each row ends on, from 1
        reader = csv.reader(StringIO(text, newline=""))
        try:
            for row in reader:
                if not any(cell.strip() for cell in row):       # an empty line, or one of commas only
                    continue
                if header is None:
                    header = [cell.strip() for cell in row]
                else:
                    self.rows.append([cell.strip() for cell in row])
                    self.lines.append(reader.line_num)
        except csv.Error as e:
            raise ValueError(f"{url} line {reader.line_num}: not a comma-separated text table ({e}). {URLS}") from None
        if header is None:
            raise ValueError(f"the table {url} is empty. {URLS}")
        if len(self.rows) > MAX_ROWS:
            raise ValueError(f"the table {url} has {len(self.rows)} rows; a row's number must fit uint32")
        self.header = header

    def cells(self, at: int) -> list[str]:
        """The cells of column `at`, one per row; a row that ends before it has an empty one."""
        return [row[at] if len(row) > at else "" for row in self.rows]

    def columns(self) -> str:
        """The table's columns as an error names them: each with the values it holds and their rows where they
        are few, examples where they are many, which is what tells a class column from a column of numbers."""
        shown: list[str] = []
        for i, name in enumerate(self.header[:LISTED]):
            counts = Counter(self.cells(i))
            if len(counts) <= VALUES_SHOWN:
                shown.append(f"{name!r}: " + (", ".join(f"{v!r} (x{counts[v]})" for v in sorted(counts))
                                              or "no rows"))
            else:
                examples = ", ".join(repr(v) for v in list(counts)[:3])
                shown.append(f"{name!r}: {len(counts)} distinct values, e.g. {examples}")
        more = f"; and {len(self.header) - LISTED} more columns" if len(self.header) > LISTED else ""
        return (f"the table {self.url} has {len(self.rows)} data rows and the columns (each with its values and "
                f"their rows): {'; '.join(shown)}{more}")

    def edges(self) -> list[int]:
        """The positions of the columns XMin, YMin, XMax and YMax, each of which the header names once."""
        keys = [_key(h) for h in self.header]
        if any(keys.count(e) != 1 for e in EDGES):
            raise ValueError(f"{NAME} reads a table with one column each of XMin, YMin, XMax and YMax (the edges "
                             "of a row's box in pixels; the headers are compared without case, spaces, '_' and "
                             f"'-'), and this table has not exactly one of "
                             f"{', '.join(e for e in EDGES if keys.count(e) != 1)}; {self.columns()}. {URLS}")
        return [keys.index(e) for e in EDGES]

    def column(self, name: object) -> int:
        """The position of the class column: the one whose header is `name`, the value of params.class_column."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("params.class_column must be the header of the column that holds each row's class "
                             f"(got {name!r}; left out, it is {CLASS_COLUMN!r}); {self.columns()}")
        at = [i for i, h in enumerate(self.header) if h == name.strip()]
        if len(at) != 1:
            raise ValueError(f"{name.strip()!r} is the header of {len(at)} columns of the table; the class of a "
                             "row is read from the one column whose header is params.class_column (left out, "
                             f"{CLASS_COLUMN!r}), spelled as the table spells it; {self.columns()}")
        return at[0]


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        path: Path = io.fetch(url)
        return path.open("rb")


def _whole(io: IO, url: str) -> bytes:
    """The whole table. A file longer than MAX_TABLE is refused before it is read."""
    with _open(io, url) as fh:
        size = fh.seek(0, 2)
        if size > MAX_TABLE:
            raise ValueError(f"{url} is {size} bytes, more than the {MAX_TABLE} this snippet reads whole for the "
                             f"table of one image. {URLS}")
        fh.seek(0)
        return fh.read()


def _number(cell: str, where: str) -> float:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a number")
    return value


def _boxes(table: _Table, height: int, width: int, image_url: str) -> np.ndarray:
    """Each row's box as y0, x0, y1, x1 on the grid, ends exclusive: the pixels [YMin, YMax) x [XMin, XMax)."""
    at = table.edges()
    out = np.zeros((len(table.rows), 4), np.int64)
    for i, (row, line) in enumerate(zip(table.rows, table.lines)):
        said = ", ".join(f"{table.header[k]} {row[k] if len(row) > k else ''}" for k in at)
        where = f"{table.url} line {line} ({said})"
        xmin, ymin, xmax, ymax = (_number(row[k] if len(row) > k else "", where) for k in at)
        if xmax <= xmin or ymax <= ymin:
            raise ValueError(f"{where}: a box needs XMin < XMax and YMin < YMax, its left, top, right and bottom "
                             "edge in pixels; this row holds no pixel, and the snippet does not guess what it "
                             "marks")
        if xmin < 0 or ymin < 0 or xmax > width or ymax > height:
            raise ValueError(f"{where}: the box reaches outside the {height} x {width} (height x width) grid "
                             f"that the header of {image_url} states. The edges are x (columns) and y (rows) in "
                             "pixels of the image, from 0 to its width and height, so this table is not of this "
                             "image: give the table and the image of one region")
        # the edges are whole numbers in the files this was written for; a fractional edge takes every pixel the
        # box reaches into
        out[i] = math.floor(ymin), math.floor(xmin), math.ceil(ymax), math.ceil(xmax)
    return out


def _classes(classes: object, column: str, holds: str) -> list[str]:
    """params.classes as the values it names, in id order. Refused: anything but a list of 1 to 255 different
    words (or whole numbers, compared as the table writes them)."""
    named: list[str] = []
    for entry in classes if isinstance(classes, (list, tuple)) else []:
        if isinstance(entry, float) and entry.is_integer():     # 3.0, as a binding that went through JSON writes it
            entry = int(entry)
        if isinstance(entry, bool) or not isinstance(entry, (int, str)) or not str(entry).strip():
            named = []
            break
        named.append(str(entry).strip())
    if not named or len(named) > MAX_CLASSES or len(set(named)) != len(named):
        raise ValueError(f"params.classes is needed with boxes: semantic: the values of column {column!r} in "
                         f"class id order, 1 to {MAX_CLASSES} of them, each once, spelled as the table spells "
                         f"them (got {str(classes)[:200]!r}). The id of a class is its position in the list, from "
                         f"1, because 0 is background. Column {column!r} of this table holds {holds}. Give every "
                         "table of one dataset the same list, so that an id is the same class in all of them; a "
                         "listed value that this table lacks is allowed")
    return named


# ---- the image ------------------------------------------------------------------------------------------------

def _voxel_size(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The pixel size along y and x as tiff-tiled-http states it, so that label and raw agree: the first OME
    image's PhysicalSizeY/X in its unit; None when the file is not OME or does not say."""
    out: dict[str, float] = {}
    if tif.is_ome and tif.ome_metadata:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    return out or None


def _grid(fh: BinaryIO, url: str) -> tuple[int, int, dict[str, float] | None]:
    """(rows, columns, pixel size) of the image: level 0 of series 0 as tifffile lists it, which is the page
    tiff-tiled-http reads (in an OME-TIFF the first image of the OME header, else the first page). Only the
    header, the IFDs and an OME-XML are read."""
    try:
        with tifffile.TiffFile(fh) as tif:
            if not tif.series:
                raise ValueError(f"{url}: the TIFF holds no image series")
            series = tif.series[0].levels[0]
            key = series.keyframe
            height, width = int(key.imagelength), int(key.imagewidth)
            planes = int(np.prod(series.shape, dtype=np.int64)) // max(int(np.prod(key.shape, dtype=np.int64)), 1)
            said = f"axes {series.axes!r}, shape {tuple(int(n) for n in series.shape)}"
            voxel = _voxel_size(tif)
    except (tifffile.TiffFileError, struct.error) as e:     # struct: a file that ends inside its header or IFD
        raise ValueError(f"{url}: not a TIFF file that tifffile can open ({e}). {URLS}") from None
    if height < 1 or width < 1:
        raise ValueError(f"{url}: level 0 of series 0 states {height} rows and {width} columns")
    if planes != 1:
        raise ValueError(f"{url}: series 0 of the TIFF is {planes} pages ({said}), a stack or a movie. The table "
                         "of one image states no page for a box, so this snippet draws on an image of one page "
                         "(grey, or RGB with its samples in the page) and not on one plane of several")
    return height, width, voxel


def _split(urls: list[str], io: IO) -> tuple[str, str]:
    """(the table's url, the image's url): the image is the one that starts as a TIFF does."""
    if len(urls) != 2:
        raise ValueError(f"{URLS}; got {len(urls)}: {urls[:LISTED]}")
    tiff: list[bool] = []
    for url in urls:
        with _open(io, url) as fh:
            tiff.append(fh.read(4) in TIFF_MAGIC)
    if tiff[0] == tiff[1]:
        raise ValueError(f"{URLS}; got {'two TIFF files' if tiff[0] else 'no TIFF file'}: {urls}. One array is "
                         "the boxes of one image: bind a label per image, each with its table and its image")
    return (urls[1], urls[0]) if tiff[0] else (urls[0], urls[1])


def open_array(src: Source, io: IO) -> Array:
    table_url, image_url = _split(list(src.urls), io)
    table = _Table(_whole(io, table_url), table_url)
    table.edges()                                   # a table of another form is said first, with its columns
    mode, classes = src.params.get("boxes"), src.params.get("classes")
    column = src.params.get("class_column", CLASS_COLUMN)
    if mode not in MODES:
        raise ValueError(f"params.boxes is needed, 'instance' or 'semantic' (got {mode!r}): 'instance' fills each "
                         "box with the 1-based number of its row, 'semantic' with the 1-based position of the "
                         f"row's class (column params.class_column, left out {CLASS_COLUMN!r}) in params.classes; "
                         f"{table.columns()}")
    named: list[str] | None = None
    if mode == "instance":
        if classes is not None or "class_column" in src.params:
            raise ValueError("params.classes and params.class_column are read with boxes: semantic only; with "
                             "boxes: instance a box holds its row's number and the class column is not read. "
                             "Leave them out, or bind boxes: semantic")
        values = np.arange(1, len(table.rows) + 1, dtype=np.uint32)
    else:
        at = table.column(column)
        if at in table.edges():
            raise ValueError(f"params.class_column {table.header[at]!r} is one of the four edge columns, not the "
                             f"column of each row's class; {table.columns()}")
        cells = table.cells(at)
        holds = _holds(cells)
        # said after the table was read, so that the error lists the values to choose from
        named = _classes(classes, table.header[at], holds)
        unnamed = sorted(set(cells) - set(named))
        if unnamed:
            raise ValueError(f"params.classes {named} does not name {_more([repr(v) for v in unnamed])}, which "
                             f"column {table.header[at]!r} of the table {table_url} holds (first on line "
                             f"{table.lines[cells.index(unnamed[0])]}; '' is an empty cell). The column holds "
                             f"{holds}. Every value of the column must be a class of the list: a box is not left "
                             "out")
        ids = {value: k + 1 for k, value in enumerate(named)}
        values = np.array([ids[cell] for cell in cells], dtype=np.uint8)
    with _open(io, image_url) as fh:
        height, width, voxel = _grid(fh, image_url)
    boxes = _boxes(table, height, width, image_url)
    return _Boxes(height, width, boxes, values, values.dtype, voxel, named)
