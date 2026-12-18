"""The boxes of one stack's CSV table, each drawn on the z plane of the image file its row names.

A stack is kept as one image file per z plane (`fov020_tp1_layer000.png` .. `layer137.png`) and its annotations
as one table, `id,filename,xmin,ymin,xmax,ymax`: a row is one object, `filename` the plane file it was marked on,
and the four numbers two opposite corners of its box in pixels of that plane (x across, y down). The urls are the
table and then the stack's image files, written as the raw array's urls, so the planes are the raw's planes in
the raw's order. A box is filled with `id + 1` (the table's ids start at 0, which is background in a label), or,
in a table without an `id` column, with the row's number from 1. A plane without rows is background.

The table states no image size: the grid is read from the header of the first image file, a TIFF or a PNG,
told apart by its first bytes and not by its name (the files this was written for are TIFFs named `.png`).

`open_array` reads the table whole, the names of the image files (a zip's directory) and that one header. `read`
paints from memory.
"""
import csv
import math
import struct
from io import StringIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SNIPPET = "csv-filename-boxes-plane-files-i891"
GLOB_CHARS = "*?["
SHOWN = 8                   # names or rows quoted in an error
NAME, ID = "filename", "id"
CORNERS = ("xmin", "ymin", "xmax", "ymax")
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
BINARY_MAGIC = TIFF_MAGIC + (b"PK\x03\x04", PNG_MAGIC[:4], b"\0\x05\x16\x07")
MAX_ID = int(np.iinfo(np.uint32).max)
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _file_name(url: str) -> str:
    """What a row names: the file's name without its folders."""
    return (_split(url)[1] or url).rsplit("/", 1)[-1]


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _expand(urls: list[str], io: IO) -> list[str]:
    """The image files the urls stand for, in plane order: the urls in binding order, a glob's files sorted by
    name (`io.expand`). That is the order in which tiff-single-plane-glob-i540 and the other one-file-per-plane
    readers take the same urls. Nothing is left out, so the planes are the raw's whatever the glob matches."""
    files: list[str] = []
    for url in urls:
        container, member = _split(url)
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            in_zip = member is not None and not container.endswith("/")
            raise ValueError(f"the image urls: {e}"
                             + (f"; the zip has {_folders(io.list(container))}" if in_zip else "")) from None
    if len(set(files)) != len(files):
        raise ValueError("the image urls (after glob expansion) name the same file twice; a plane is one file")
    return files


def _fetch_bytes(io: IO, url: str) -> bytes:
    """The whole file: read by range, or staged where ranges will not do (a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of an image file, from its header: a TIFF's first page or a PNG's IHDR. Which of the two
    it is, its first bytes say; its name does not."""
    try:
        fh = io.open(url)
    except NeedsFetch:              # a deflated zip member: staged whole
        fh = io.fetch(url).open("rb")
    with fh:
        magic = fh.read(8)
        if magic == PNG_MAGIC:
            head = fh.read(16)      # chunk length, 'IHDR', width, height
            if len(head) != 16 or head[4:8] != b"IHDR":
                raise ValueError(f"{url}: a PNG whose first chunk is not IHDR; its size cannot be read")
            width, height = struct.unpack(">II", head[8:16])
        elif magic[:4] in TIFF_MAGIC:
            fh.seek(0)
            try:
                with tifffile.TiffFile(fh) as tif:
                    page = tif.pages[0]
                    height, width = int(page.imagelength), int(page.imagewidth)
            except (tifffile.TiffFileError, IndexError) as e:      # not a TIFF after all, or one without a page
                raise ValueError(f"{url}: starts as a TIFF ({magic[:4]!r}) but its first page cannot be read "
                                 f"({e}), so the planes' height and width are not known") from None
        else:
            raise ValueError(f"{url} is neither a TIFF nor a PNG (it starts {magic!r}). It is the first image "
                             "file of the urls, whose header gives the planes' height and width: give, after the "
                             "table, the urls of the raw array, matching its image files only (a macOS sidecar "
                             "'._name' is not an image)")
    if height < 1 or width < 1:
        raise ValueError(f"{url}: its header states the size {height} x {width} (height x width)")
    return height, width


def _table(url: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data[:4] in BINARY_MAGIC:
        raise ValueError(f"{url} is not a text table (it starts {data[:4]!r}): the first url must be the CSV "
                         "table of the stack, the urls after it the stack's image files")
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline="")) if any(c.strip() for c in r)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a UTF-8 comma-separated table: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row; it has {len(rows)} line(s)"
                         + (f", the first {','.join(rows[0])[:120]!r}" if rows else ""))
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: row {n} has {len(r)} cells, the header {len(rows[0])}: "
                             f"{','.join(r)[:120]!r}")
    return [h.strip() for h in rows[0]], [[c.strip() for c in r] for r in rows[1:]]


def _columns(header: list[str], rows: list[list[str]]) -> str:
    """What the table offers: its headers, each with the first row's cell."""
    shown = [f"{h!r} (e.g. {rows[0][i][:32]!r})" for i, h in enumerate(header)]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} in all)" if len(shown) > 40 else "")


def _number(cell: str, where: str) -> float:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a number")
    return value


class _Boxes:
    """Filled boxes on the planes of a stack, each plane a (ny, nx) grid. A pixel holds the value of the smallest
    box of its plane that covers it (boxes are painted largest first, table order breaking ties); 0 where none
    does."""
    axes = "zyx"                # also for a stack of one file
    voxel_size_nm = None        # a table of pixel boxes states no pixel size
    access = "plane"            # the boxes are in memory after open: a whole plane costs no more than a part of it
    dtype = np.dtype("uint32")

    def __init__(self, n_planes: int, grid: tuple[int, int], plane_of: np.ndarray, boxes: np.ndarray,
                 values: np.ndarray):
        self.shape = (n_planes,) + grid
        self._planes: dict[int, tuple[np.ndarray, np.ndarray]] = {}     # plane: rows of y0, x0, y1, x1; values
        for z in np.unique(plane_of).tolist():
            b, v = boxes[plane_of == z], values[plane_of == z]
            order = np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")
            self._planes[z] = (b[order], v[order])

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if z in self._planes:
            b, values = self._planes[z]
            for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
                by0, bx0, by1, bx1 = (int(v) for v in b[k])
                out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = values[k]
        return out

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    out[i] = self._plane(z, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) < 2:
        raise ValueError(f"{SNIPPET} reads the table of one stack (the first url) and then the image files of "
                         "that stack, one per z plane (the urls of the raw array, e.g. <zip url>::<glob>), got "
                         f"{len(src.urls)} url(s)")
    table_url = src.urls[0]
    if any(ch in (_split(table_url)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the first url must be the one CSV table of the stack, not a glob: {table_url}")

    # the planes: names only
    images = _expand(list(src.urls[1:]), io)
    plane_at: dict[str, int] = {}
    for z, url in enumerate(images):
        other = plane_at.setdefault(_file_name(url), z)
        if other != z:
            raise ValueError(f"the image urls name two files called {_file_name(url)!r} ({images[other]} and "
                             f"{url}); a row names its plane by the file's name without folders, so the image "
                             "urls must be the files of one stack in one folder")
    offered = (f"the urls stand for {len(images)} image files, {_file_name(images[0])!r}"
               + (f" to {_file_name(images[-1])!r}" if len(images) > 1 else ""))

    # the table
    header, rows = _table(table_url, _fetch_bytes(io, table_url))
    lacking = [c for c in (NAME,) + CORNERS if header.count(c) != 1] + ([ID] if header.count(ID) > 1 else [])
    if lacking:
        raise ValueError(f"{table_url}: this snippet reads a table with one column each of {NAME!r} (the image "
                         f"file a row is on) and {', '.join(map(repr, CORNERS))} (two corners of its box in "
                         f"pixels), and at most one {ID!r}; this table has not exactly one {_some(lacking)}. "
                         f"Its columns are {_columns(header, rows)}")
    at_name, at_corner = header.index(NAME), [header.index(c) for c in CORNERS]

    # each row's plane
    plane_of = np.zeros(len(rows), np.int64)
    unknown: list[str] = []
    for i, r in enumerate(rows):
        z = plane_at.get(r[at_name].replace("\\", "/").rsplit("/", 1)[-1])
        if z is None:
            unknown.append(f"row {i + 2} {r[at_name][:60]!r}")
        plane_of[i] = -1 if z is None else z
    if unknown:
        more = "; ..." if len(unknown) > SHOWN else ""
        raise ValueError(f"{table_url}: {len(unknown)} of the {len(rows)} rows name in {NAME!r} a file that is not "
                         f"among the image urls: {'; '.join(unknown[:SHOWN])}{more}. "
                         f"{offered[0].upper() + offered[1:]}. Every row must be on a plane of the stack: give "
                         "the table of the stack whose image files the urls name, and the urls of the whole raw "
                         "array")

    # the grid, and each row's box on it
    ny, nx = _grid(io, images[0])
    boxes = np.zeros((len(rows), 4), np.int64)
    for i, r in enumerate(rows):
        where = f"{table_url} row {i + 2} ({', '.join(f'{c} {r[at]}' for c, at in zip(CORNERS, at_corner))})"
        xa, ya, xb, yb = (math.floor(_number(r[at], where)) for at in at_corner)
        # two opposite corners in either order (some rows have ymin > ymax); both corner pixels are in the box
        x0, x1, y0, y1 = min(xa, xb), max(xa, xb) + 1, min(ya, yb), max(ya, yb) + 1
        if x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
            raise ValueError(f"{where}: the box lies outside the {ny} x {nx} (height x width) plane that the "
                             f"header of {images[0]} states; the corners are x (columns) and y (rows) in pixels "
                             "of the image files, so this table is not of these images")
        boxes[i] = max(y0, 0), max(x0, 0), min(y1, ny), min(x1, nx)     # a box over the edge keeps its part inside

    # each row's value
    values = np.arange(1, len(rows) + 1, dtype=np.uint32)       # without an id column: the row's number
    if ID in header:
        at_id = header.index(ID)
        for i, r in enumerate(rows):
            where = f"{table_url} row {i + 2} column {ID!r}"
            number = _number(r[at_id], where)
            if number != int(number) or not 0 <= number < MAX_ID:
                raise ValueError(f"{where}: {r[at_id][:40]!r} is not a whole number in 0..{MAX_ID - 1}; a box is "
                                 f"filled with {ID} + 1")
            values[i] = int(number) + 1                         # ids start at 0, which is background in a label
    return _Boxes(len(images), (ny, nx), plane_of, boxes, values)
