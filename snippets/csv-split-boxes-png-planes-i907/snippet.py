"""The boxes of a split's CSV table, each filled on the z plane of the PNG file its row names.

A dataset keeps its image stacks as one PNG per z plane (`s3d_fov112_tp2_layer026.png`), the stacks of a split
together in one folder, and the annotations of the whole split as one table with a header, one row per box:
`id`, `filename` (the bare name of the plane's PNG) and `xmin`, `ymin`, `xmax`, `ymax`, the box's edges in pixels
of that plane. The columns are found by their headers, because their order differs between the tables of one
dataset (`id,filename,xmin,ymin,xmax,ymax` and `filename,xmin,ymin,xmax,ymax,id`).

The urls are the table and then the image files, written as the raw array's urls, so the planes are the raw's
planes in the raw's order: a whole split's folder, or the files of one stack. The rows of the table's other
image files are then left out, each after its file was found beside the array's in the zip's directory; a row
whose file is in neither place raises.

A box is filled with `id + 1`: the ids are track numbers that start at 0 (background in a label) and are counted
anew in every stack, one number for a spine on all the layers it is seen on. A row with a negative id (`-1`) is
a box without a track and gets a value of its own, after the table's largest.

`open_array` reads the table whole, the names of the image files (a zip's directory) and the header of the first
image file, which gives the planes' height and width. `read` paints from memory.
"""
import csv
import math
import re
import struct
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SNIPPET = "csv-split-boxes-png-planes-i907"
GLOB_CHARS = "*?["
SHOWN = 8                   # names or rows quoted in an error
NAME, ID = "filename", "id"
EDGES = ("xmin", "ymin", "xmax", "ymax")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
BINARY_MAGIC = (b"PK\x03\x04", PNG_MAGIC[:4], b"II*\0", b"MM\0*", b"\0\x05\x16\x07")
MAX_VALUE = int(np.iinfo(np.uint32).max)
LAST_NUMBER = re.compile(r"\d+(?=\D*$)")
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _file_name(name: str) -> str:
    """What a row names: a file's name without its folders."""
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _url_name(url: str) -> str:
    return _file_name(_split(url)[1] or url)


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, for an error."""
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items())]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _stacks(names: list[str]) -> str:
    """File names gathered by what they share when their last number is left out ('s3d_fov006_tp1_layer*.png'),
    each with its number of files: the stacks a table has rows for, for an error."""
    count: dict[str, int] = {}
    for n in names:
        key = LAST_NUMBER.sub("*", n, count=1)
        count[key] = count.get(key, 0) + 1
    shown = [f"{key!r} ({n} files)" for key, n in sorted(count.items())]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} in all)" if len(shown) > 40 else "")


def _expand(urls: list[str], io: IO) -> list[str]:
    """The image files the urls stand for, in plane order: the urls in binding order, a glob's files sorted by
    name (`io.expand`), which is the order of png-zip-grey-glob-krokicki-92 and the other one-file-per-plane
    readers. Nothing is left out, so the planes are the raw's whatever the glob matches."""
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


def _beside(urls: list[str], files: list[str], io: IO) -> set[str]:
    """The names of all the files in the folders that hold the image files: what the zip's directory lists
    directly in the folder of each image member, and what the index of a globbed directory lists. A plain url
    has no listing, so nothing is known to lie beside it."""
    names: set[str] = set()
    for url in urls:
        container, member = _split(url)
        if member is not None and container.endswith("/"):      # a directory glob
            names.update(n for n in io.list(container) if not n.endswith("/"))
    folders: set[tuple[str, str]] = set()
    for url in files:
        container, member = _split(url)
        if member is not None:                                  # a zip member
            folders.add((container, member.rpartition("/")[0]))
    for container, folder in sorted(folders):
        prefix = folder + "/" if folder else ""
        names.update(n[len(prefix):] for n in io.list(container)
                     if n.startswith(prefix) and not n.endswith("/") and "/" not in n[len(prefix):])
    return names


def _fetch_bytes(io: IO, url: str) -> bytes:
    """The whole file: read by range, or staged where ranges will not do (a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of a PNG, from its IHDR chunk."""
    try:
        fh = io.open(url)
    except NeedsFetch:              # a deflated zip member: staged whole
        fh = io.fetch(url).open("rb")
    with fh:
        head = fh.read(24)          # signature, chunk length, 'IHDR', width, height
    if head[:8] != PNG_MAGIC:
        raise ValueError(f"{url} is not a PNG (it starts {head[:8]!r}). It is the first image file of the urls, "
                         "whose header gives the planes' height and width: give, after the table, the urls of "
                         "the raw array, matching its PNG files only")
    if len(head) != 24 or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG whose first chunk is not IHDR; its size cannot be read")
    width, height = struct.unpack(">II", head[16:24])
    if height < 1 or width < 1:
        raise ValueError(f"{url}: its header states the size {height} x {width} (height x width)")
    return height, width


def _table(url: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data[:4] in BINARY_MAGIC:
        raise ValueError(f"{url} is not a text table (it starts {data[:4]!r}): the first url must be the CSV "
                         "table of the boxes, the urls after it the image files")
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


def _values(table_url: str, cells: list[str]) -> list[int]:
    """The label value of every row of the table, from its id: id + 1 for a track number (0 and up), and for a
    row without one (a negative id) a value of its own, the first free after the table's largest, in table
    order. They are taken over the whole table, so a box has the same value whichever image files are bound."""
    ids: list[int] = []
    for i, cell in enumerate(cells):
        where = f"{table_url} row {i + 2} column {ID!r}"
        number = _number(cell, where)
        if number != int(number):
            raise ValueError(f"{where}: {cell[:40]!r} is not a whole number; a box is filled with {ID} + 1")
        ids.append(int(number))
    free = max(max(ids) + 2, 1)
    values: list[int] = []
    for number in ids:
        values.append(number + 1 if number >= 0 else free)
        free += number < 0
    if max(values) > MAX_VALUE:
        raise ValueError(f"{table_url}: column {ID!r} reaches {max(ids)}, and a box is filled with {ID} + 1 in a "
                         f"label of uint32 (up to {MAX_VALUE})")
    return values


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
        order = np.argsort(plane_of, kind="stable")
        starts = np.flatnonzero(np.diff(plane_of[order], prepend=-1))
        for rows in np.split(order, starts[1:]):
            b, v = boxes[rows], values[rows]
            by_area = np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")
            self._planes[int(plane_of[rows[0]])] = (b[by_area], v[by_area])

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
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
        raise ValueError(f"{SNIPPET} reads the table of a split's boxes (the first url) and then the image files "
                         "the array is made of, one PNG per z plane (the urls of the raw array, e.g. "
                         f"<zip url>::<glob>), got {len(src.urls)} url(s)")
    table_url = src.urls[0]
    if any(ch in (_split(table_url)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the first url must be the one CSV table of the boxes, not a glob: {table_url}")

    # the planes: names only
    image_urls = list(src.urls[1:])
    images = _expand(image_urls, io)
    plane_at: dict[str, int] = {}
    for z, url in enumerate(images):
        other = plane_at.setdefault(_url_name(url), z)
        if other != z:
            raise ValueError(f"the image urls name two files called {_url_name(url)!r} ({images[other]} and "
                             f"{url}); a row names its plane by the file's name without folders, so the image "
                             "urls must be files of one folder")
    offered = (f"the urls stand for {len(images)} image files, {_url_name(images[0])!r}"
               + (f" to {_url_name(images[-1])!r}" if len(images) > 1 else ""))

    # the table
    header, rows = _table(table_url, _fetch_bytes(io, table_url))
    lacking = [repr(c) for c in (ID, NAME) + EDGES if header.count(c) != 1]
    if lacking:
        raise ValueError(f"{table_url}: this snippet reads a table with one column each of {ID!r} (the box's "
                         f"track number), {NAME!r} (the image file a row is on) and "
                         f"{', '.join(map(repr, EDGES))} (the box's edges in pixels); this table has not exactly "
                         f"one {', '.join(lacking)}. Its columns are {_columns(header, rows)}")
    at_id, at_name, at_edge = header.index(ID), header.index(NAME), [header.index(c) for c in EDGES]
    values = _values(table_url, [r[at_id] for r in rows])

    # the rows of the array's planes; the others must be rows of files that lie beside the array's
    named = [_file_name(r[at_name]) for r in rows]
    mine = [i for i, name in enumerate(named) if name in plane_at]
    if len(mine) < len(rows):
        beside = _beside(image_urls, images, io)
        unknown = [f"row {i + 2} {rows[i][at_name][:60]!r}" for i, name in enumerate(named)
                   if name not in plane_at and name not in beside]
        if unknown:
            raise ValueError(f"{table_url}: {len(unknown)} of the {len(rows)} rows name in {NAME!r} a file that is "
                             f"neither among the image urls nor beside them in their folder: {_some(unknown)}. "
                             f"{offered[0].upper() + offered[1:]}. A row is left out only when its file is "
                             "found beside the array's (another stack of the same split, in a zip or a globbed "
                             "directory): give the table of the split whose image files the urls name")
    if not mine:
        raise ValueError(f"{table_url}: none of its {len(rows)} rows is on an image file of the urls "
                         f"({offered}), so the table states no box for this array and nothing says that it holds "
                         f"none. The table has rows for {_stacks(sorted(set(named)))}")

    # the grid, and each row's box on it
    ny, nx = _grid(io, images[0])
    boxes = np.zeros((len(mine), 4), np.int64)
    for k, i in enumerate(mine):
        r = rows[i]
        where = f"{table_url} row {i + 2} ({', '.join(f'{c} {r[at]}' for c, at in zip(EDGES, at_edge))})"
        xa, ya, xb, yb = (_number(r[at], where) for at in at_edge)
        if xa == xb or ya == yb:
            raise ValueError(f"{where}: a box without width or height; its edges enclose no pixel")
        # edges, not pixel indices: pixel i spans i to i + 1, and a box holds every pixel its inside reaches into
        x0, x1 = math.floor(min(xa, xb)), math.ceil(max(xa, xb))
        y0, y1 = math.floor(min(ya, yb)), math.ceil(max(ya, yb))
        if x1 <= 0 or y1 <= 0 or x0 >= nx or y0 >= ny:
            raise ValueError(f"{where}: the box lies outside the {ny} x {nx} (height x width) plane that the "
                             f"header of {images[0]} states; the edges are x (columns) and y (rows) in pixels "
                             "of the image files, so this table is not of these images")
        boxes[k] = max(y0, 0), max(x0, 0), min(y1, ny), min(x1, nx)     # a box over the edge keeps its part inside
    plane_of = np.array([plane_at[named[i]] for i in mine], np.int64)
    return _Boxes(len(images), (ny, nx), plane_of, boxes, np.array([values[i] for i in mine], np.uint32))
