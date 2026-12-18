"""The boxes of one CSV table, stated as fractions of their image's width and height, each filled on the z plane
of the PNG file its row names.

A detection dataset keeps its images as one PNG per file (`images/image-100.png`) and all its boxes in one table
with a header, one row per box:

    image_id,image,xmin,ymin,xmax,ymax,label
    100,image-100.png,0.0,0.0,0.09839921236872813,0.1594406359393232,rbc

`image` is the bare file name of the PNG the box lies on (many rows per image, the images in no particular
order), `xmin`, `ymin`, `xmax`, `ymax` are the box's edges as fractions 0 to 1 of that image's width (x) and
height (y), and `label` is the box's class.

The urls are the table and then the image files, written as the raw array's urls, so the planes are the raw's
planes in the raw's order. A row finds its plane by its file name; a row whose file is not among the urls raises.
A box is filled with its 1-based number among its image's rows (`boxes: instance`) or with the 1-based position
of its `label` in `classes` (`boxes: semantic`). Where the table states one box twice under two classes, a
semantic array takes the class of the row that `same_box` says.

`open_array` reads the table whole and the header of the first image file, which gives the planes' height and
width. `read` reads the header of each image whose plane it is asked for (once), because a row's fractions are
of its own image's size, and paints the boxes from memory.
"""
import csv
import math
import struct
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SNIPPET = "csv-fraction-boxes-png-planes-i1083"
GLOB_CHARS = "*?["
SHOWN = 8                   # names or rows quoted in an error
NAME, CLASS = "image", "label"
EDGES = ("xmin", "ymin", "xmax", "ymax")
MODES = ("instance", "semantic")
PICKS = ("first", "last")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
BINARY_MAGIC = (b"PK\x03\x04", PNG_MAGIC[:4], b"II*\0", b"MM\0*", b"\xff\xd8\xff")
WHOLE = 1e-6                # an edge this near a pixel boundary (in pixels) lies on it: 0.1 * 30 is 3, not 3.0000000000000004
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
    """The file name a url ends in: a zip member's, or the last part of a plain url's path (without a query)."""
    container, member = _split(url)
    return _file_name(member if member is not None else container.split("?", 1)[0].split("#", 1)[0])


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, for an error."""
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _counts(cells: list[str]) -> str:
    """What a column offers: its values in order of first appearance, each with its number of rows."""
    count: dict[str, int] = {}
    for c in cells:
        count[c] = count.get(c, 0) + 1
    shown = [f"{c[:40]!r} ({n} boxes)" for c, n in count.items()]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} values in all)" if len(shown) > 40 else "")


def _expand(urls: list[str], io: IO) -> list[str]:
    """The image files the urls stand for, in plane order: the urls in binding order, a glob's files sorted by
    name (`io.expand`), which is the order of image-tiles-glob-i403 and the other one-file-per-plane readers."""
    files: list[str] = []
    for url in urls:
        try:
            files += io.expand(url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"the image urls: {e}") from None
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


def _png_size(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of a PNG, from its IHDR chunk."""
    try:
        fh = io.open(url)
    except NeedsFetch:              # a deflated zip member: staged whole
        fh = io.fetch(url).open("rb")
    with fh:
        head = fh.read(24)          # signature, chunk length, 'IHDR', width, height
    if head[:8] != PNG_MAGIC:
        raise ValueError(f"{url} is not a PNG (it starts {head[:8]!r}). The urls after the table are the image "
                         "files of the raw array, PNGs, whose headers give the width and height that a row's "
                         "fractions are of")
    if len(head) != 24 or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG whose first chunk is not IHDR; its size cannot be read")
    width, height = struct.unpack(">II", head[16:24])
    if height < 1 or width < 1:
        raise ValueError(f"{url}: its header states the size {height} x {width} (height x width)")
    return height, width


def _table(url: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data.startswith(BINARY_MAGIC):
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


def _fraction(cell: str, where: str) -> float:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a number")
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{where}: {cell[:40]!r} is not a fraction of the image's width or height (0 at its left "
                         "and top edge, 1 at its right and bottom edge). This snippet reads no edges in pixels "
                         "and no box that leaves its image; such a table needs another snippet")
    return value


def _span(low: float, high: float, n: int) -> tuple[int, int]:
    """The pixels [first, end) that the stretch low..high of an axis of n pixels reaches into. Pixel i spans
    i / n to (i + 1) / n; an edge within WHOLE of a pixel boundary lies on it."""
    a, b = low * n, high * n
    a = round(a) if abs(a - round(a)) < WHOLE else a
    b = round(b) if abs(b - round(b)) < WHOLE else b
    first = min(math.floor(a), n - 1)
    return first, max(min(math.ceil(b), n), first + 1)      # a box thinner than a pixel still has its pixel


class _Boxes:
    """Filled boxes on the planes of a stack of image files, each plane a (ny, nx) grid. A pixel holds the value
    of the smallest box of its plane that covers it (boxes are painted largest first, table order breaking
    ties); 0 where none does."""
    axes = "zyx"                # also for one image file
    voxel_size_nm = None        # a table of fractions states no pixel size
    access = "plane"            # a plane costs its image's header (in practice the file) and nothing per region
    dtype = np.dtype("uint32")

    def __init__(self, io: IO, images: list[str], grid: tuple[int, int], plane_of: np.ndarray, boxes: np.ndarray,
                 values: np.ndarray):
        self.shape = (len(images),) + grid
        self._io, self._images = io, images
        self._seen = {0}        # planes whose image's header was read: the first gave the grid
        self._planes: dict[int, tuple[np.ndarray, np.ndarray]] = {}     # plane: rows of y0, x0, y1, x1; values
        order = np.argsort(plane_of, kind="stable")
        starts = np.flatnonzero(np.diff(plane_of[order], prepend=-1))
        for rows in np.split(order, starts[1:]):
            b, v = boxes[rows], values[rows]
            by_area = np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")
            self._planes[int(plane_of[rows[0]])] = (b[by_area], v[by_area])

    def _check(self, z: int) -> None:
        """A row's fractions are of its own image's width and height, so the image of a plane must have the
        size the boxes were laid out on. Its header is read once; this also finds a url that names no file."""
        if z not in self._seen:
            size = _png_size(self._io, self._images[z])
            if size != self.shape[1:]:
                raise ValueError(f"{self._images[z]} is {size[0]} x {size[1]} (height x width) and "
                                 f"{self._images[0]}, the first image file, {self.shape[1]} x {self.shape[2]}. "
                                 "Images of differing size are not the planes of one array: bind the files of "
                                 "each size as an array of their own, with this table's rows for them")
            self._seen.add(z)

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
                self._check(z)
                if z in self._planes:
                    out[i] = self._plane(z, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) < 2:
        raise ValueError(f"{SNIPPET} reads the CSV table of the boxes (the first url) and then the image files "
                         "the array is made of, one PNG per z plane (the urls of the raw array, in its order), "
                         f"got {len(src.urls)} url(s)")
    table_url = src.urls[0]
    if any(ch in (_split(table_url)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the first url must be the one CSV table of the boxes, not a glob: {table_url}")

    # the planes: names only
    images = _expand(list(src.urls[1:]), io)
    plane_at: dict[str, int] = {}
    for z, url in enumerate(images):
        other = plane_at.setdefault(_url_name(url), z)
        if other != z:
            raise ValueError(f"the image urls name two files called {_url_name(url)!r} ({images[other]} and "
                             f"{url}); a row names its plane by the file's name without folders, so the image "
                             "urls must be files of one folder")

    # the table and its columns
    header, rows = _table(table_url, _fetch_bytes(io, table_url))
    lacking = [repr(c) for c in (NAME,) + EDGES if header.count(c) != 1]
    if lacking:
        raise ValueError(f"{table_url}: this snippet reads a table with one column each of {NAME!r} (the file "
                         f"name of the image a row is on) and {', '.join(map(repr, EDGES))} (the box's edges as "
                         "fractions 0 to 1 of that image's width and height), and for boxes: semantic one of "
                         f"{CLASS!r} (the box's class); this table has not exactly one {', '.join(lacking)}. "
                         f"Its columns are {_columns(header, rows)}")
    at_name, at_edge = header.index(NAME), [header.index(c) for c in EDGES]
    classes_of = [r[header.index(CLASS)] for r in rows] if header.count(CLASS) == 1 else None
    offers = (f"the table's {CLASS!r} column holds {_counts(classes_of)}" if classes_of is not None else
              f"the table has not exactly one column {CLASS!r} (its columns are {_columns(header, rows)}), so "
              "only boxes: instance can be read from it")

    # params
    mode, classes, pick = src.params.get("boxes"), src.params.get("classes"), src.params.get("same_box")
    if mode not in MODES:
        raise ValueError(f"params.boxes must be 'instance' (a box is filled with its 1-based number among the "
                         f"rows of its image, in table order) or 'semantic' (with the 1-based position of its "
                         f"{CLASS!r} in params.classes), got {mode!r}; {offers}")
    if mode == "instance" and classes is not None:
        raise ValueError("params.classes goes with boxes: semantic only; boxes: instance numbers the boxes of "
                         "each image and reads no class")
    if mode == "instance" and pick is not None:
        raise ValueError("params.same_box goes with boxes: semantic only; with boxes: instance every row is a "
                         "box with a number of its own, and of two rows of one box the later is on top")
    if mode == "semantic":
        if classes_of is None:
            raise ValueError(f"{table_url}: boxes: semantic needs the class of each box, and {offers}")
        if (not isinstance(classes, list) or not classes or not all(isinstance(c, str) for c in classes)
                or len(set(classes)) != len(classes)):
            raise ValueError(f"boxes: semantic needs params.classes, a list of the distinct {CLASS!r} values in "
                             f"class id order (id = position, from 1), got {classes!r}; {offers}")
        unlisted = [c for c in classes_of if c not in classes]
        if unlisted:
            raise ValueError(f"{table_url}: params.classes {classes!r} lacks {CLASS!r} values that boxes have: "
                             f"{_counts(unlisted)}. Every value must be listed, so that no box is dropped "
                             f"unseen; {offers}")

    # every row lies on an image file of the urls
    named = [_file_name(r[at_name]) for r in rows]
    unknown = [f"row {i + 2} {rows[i][at_name][:60]!r}" for i, name in enumerate(named) if name not in plane_at]
    if unknown:
        files = sorted(set(named) - set(plane_at))
        raise ValueError(f"{table_url}: {len(unknown)} of the {len(rows)} rows name in {NAME!r} a file that is "
                         f"not among the image urls: {_some(unknown)}. The urls stand for {len(images)} image "
                         f"files, {_url_name(images[0])!r} to {_url_name(images[-1])!r}, and the table names "
                         f"{len(set(named))} files, of which these {len(files)} are not among the urls: "
                         f"{_some([repr(f) for f in files])}. Give, after the table, the urls of the image "
                         "files the table names (the urls of the raw array, in its order); no row is dropped")

    # each row's edges
    edges: list[tuple[float, float, float, float]] = []
    for i, r in enumerate(rows):
        where = f"{table_url} row {i + 2} ({', '.join(f'{c} {r[at]}' for c, at in zip(EDGES, at_edge))})"
        xa, ya, xb, yb = (_fraction(r[at], where) for at in at_edge)
        if xa >= xb or ya >= yb:
            raise ValueError(f"{where}: xmin must be below xmax and ymin below ymax; this box has no width or "
                             "no height, or its edges are exchanged")
        edges.append((xa, ya, xb, yb))

    # semantic: a box that the table states under several classes has the class of one of its rows
    kept = list(range(len(rows)))
    if mode == "semantic":
        same: dict[tuple[str, tuple[float, float, float, float]], list[int]] = {}
        for i in kept:
            same.setdefault((named[i], edges[i]), []).append(i)
        twice = [at for at in same.values() if len({classes_of[i] for i in at}) > 1]
        stated = [f"{named[at[0]]!r} ({', '.join(f'{c} {rows[at[0]][k]}' for c, k in zip(EDGES, at_edge))}): "
                  + ", ".join(f"row {i + 2} {classes_of[i]!r}" for i in at) for at in twice]
        if twice and pick not in PICKS:
            raise ValueError(f"{table_url}: {len(twice)} boxes are stated by several rows under different "
                             f"{CLASS!r} values, and a pixel has one class: {_some(stated)}. Look at these boxes "
                             "on their images and set params.same_box: 'first' (such a box has the class of "
                             f"its first row) or 'last' (of its last row), got {pick!r}; the rows not taken "
                             "are left out")
        if not twice and pick is not None:
            raise ValueError(f"{table_url}: params.same_box says which row gives the class of a box that "
                             f"several rows state under different {CLASS!r} values; this table has no such "
                             "box, so leave it out")
        dropped = {i for at in twice for i in (at[1:] if pick == "first" else at[:-1])}
        kept = [i for i in kept if i not in dropped]

    # the grid, and each row's box on it
    ny, nx = _png_size(io, images[0])
    boxes = np.zeros((len(kept), 4), np.int64)
    values = np.zeros(len(kept), np.uint32)
    count: dict[str, int] = {}      # rows seen so far of each image
    for k, i in enumerate(kept):
        xa, ya, xb, yb = edges[i]
        (y0, y1), (x0, x1) = _span(ya, yb, ny), _span(xa, xb, nx)
        boxes[k] = y0, x0, y1, x1
        count[named[i]] = count.get(named[i], 0) + 1
        values[k] = count[named[i]] if mode == "instance" else classes.index(classes_of[i]) + 1
    plane_of = np.array([plane_at[named[i]] for i in kept], np.int64)
    return _Boxes(io, images, (ny, nx), plane_of, boxes, values)
