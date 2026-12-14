"""The classified cell points of one image, from a comma-separated table that holds the points of many images,
marked on the grid of that image's PNG.

The table is the `classifications.csv` of the CRIC Cervix collection: a header line
`image_id,image_filename,image_doi,cell_id,bethesda_system,nucleus_x,nucleus_y` and one row per classified cell,
the rows of all images in one file. A label is bound with two urls, the table and the PNG it is placed on (told
apart by their first bytes), and `params.image`, the `image_filename` whose rows are taken: the PNG's url need not
carry its name. `nucleus_x` is the pixel column and `nucleus_y` the pixel row, both counted from 1. The label is
`yx` uint8 on the PNG's grid, 0 where there is no point and, at each point's pixel (or in a disc of
`params.radius` pixels around it), the 1-based position of its `bethesda_system` value in `params.classes`.

`open_array` reads the table and the first 24 bytes of the PNG (its IHDR: width and height); no pixel is decoded.
The plane is painted at the first `read` and kept.
"""
import csv
from collections import Counter
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-class-points-png-grid-krokicki-544"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 24                   # a PNG's signature (8), the IHDR chunk's length and type (8), width and height (8)
IMAGE, CLASS, X, Y = "image_filename", "bethesda_system", "nucleus_x", "nucleus_y"      # the columns that are read
ABOUT = ("image_id", "image_doi")       # columns that an error's list of images quotes, when the table has them
SHOWN = 40                  # images listed in an error before the list is cut

Row = tuple[int, list[str]]             # (line of the file, fields)
Point = tuple[int, int, int]            # (pixel row, pixel column, label value), rows and columns from 0


def _start(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of the file, by range when the host allows, else from the staged file."""
    try:
        with io.open(url) as fh:
            return fh.read(n)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        with open(io.fetch(url), "rb") as fh:
            return fh.read(n)


def _whole(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _grid(head: bytes, url: str) -> tuple[int, int]:
    """(height, width) from the IHDR chunk, which follows a PNG's signature."""
    if len(head) < HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url}: not a PNG file: header={head[:8]!r}")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    if not width or not height:
        raise ValueError(f"{url}: IHDR {width}x{height} is not an image size")
    return height, width


def _table(data: bytes, url: str) -> tuple[dict[str, int], list[Row]]:
    """(column name -> field index, the rows after the header); blank lines are passed over."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a UTF-8 text table: header={data[:8]!r}") from None
    reader = csv.reader(StringIO(text, newline=""))
    rows: list[Row] = []
    try:
        for fields in reader:
            if any(f.strip() for f in fields):
                rows.append((reader.line_num, [f.strip() for f in fields]))
    except csv.Error as e:
        raise ValueError(f"{url}: line {reader.line_num} is not comma-separated text: {e}") from None
    header = rows[0][1] if rows else []
    if lacking := [c for c in (IMAGE, CLASS, X, Y) if header.count(c) != 1]:
        raise ValueError(f"{url}: not a classifications table: its first line names the columns {header[:12]} and "
                         f"lacks (or repeats) {lacking}; {NAME} reads a comma-separated table with the columns "
                         f"{IMAGE}, {CLASS}, {X} and {Y}")
    for line, fields in rows[1:]:
        if len(fields) != len(header):
            raise ValueError(f"{url} line {line}: {len(fields)} fields under a header of {len(header)}: "
                             f"{','.join(fields)[:120]!r}; the table is cut short or not this format")
    return {c: header.index(c) for c in (IMAGE, CLASS, X, Y, *ABOUT) if header.count(c) == 1}, rows[1:]


def _images(col: dict[str, int], rows: list[Row]) -> str:
    """What the table offers params.image: each image_filename in table order, with what the table says of it."""
    count = Counter(fields[col[IMAGE]] for _, fields in rows)
    about = {}
    for _, fields in rows:
        about.setdefault(fields[col[IMAGE]], [f"{c} {fields[col[c]]}" for c in ABOUT if c in col])
    shown = [f"{name!r} ({', '.join(about[name] + [f'{n} point' + 's' * (n != 1)])})"
             for name, n in list(count.items())[:SHOWN]]
    cut = f"; ... (the first {SHOWN} of {len(count)}, in table order)" if len(count) > SHOWN else ""
    return f"rows for {len(count)} images: " + "; ".join(shown) + cut


def _points(col: dict[str, int], rows: list[Row], image: str, classes: list[str], grid: tuple[int, int],
            table_url: str, png_url: str) -> list[Point]:
    """The points of `image` as pixels of its grid, in table order."""
    h, w = grid
    points: list[Point] = []
    for line, fields in rows:
        if fields[col[IMAGE]] != image:
            continue
        where = f"{table_url} line {line} ({image})"
        try:
            x, y = int(fields[col[X]]), int(fields[col[Y]])
        except ValueError:
            raise ValueError(f"{where}: {X}={fields[col[X]]!r} {Y}={fields[col[Y]]!r} are not whole numbers") from None
        if not (1 <= x <= w and 1 <= y <= h):
            raise ValueError(f"{where}: {X}={x} {Y}={y} is no pixel of {png_url}, {w} x {h} (width x height): the "
                             f"table counts columns 1..{w} and rows 1..{h}. Either the PNG is not the image that "
                             f"params.image names, or the table does not count pixels of this image from 1")
        points.append((y - 1, x - 1, classes.index(fields[col[CLASS]]) + 1))
    return points


def _paint(points: list[Point], h: int, w: int, radius: int) -> np.ndarray:
    """The plane: 0, and a point's value at its pixel, or on every pixel within `radius` of it that has no nearer
    point. Of two points equally near (so also of two in one pixel) the one earlier in the table is kept."""
    out = np.zeros((h, w), np.uint8)
    best = np.full((h, w), radius * radius + 1, np.int64)       # squared distance to the nearest point so far
    for r, c, value in points:                                  # in table order: only a nearer one replaces
        ya, yb, xa, xb = max(r - radius, 0), min(r + radius + 1, h), max(c - radius, 0), min(c + radius + 1, w)
        d2 = (np.arange(ya, yb)[:, None] - r) ** 2 + (np.arange(xa, xb)[None, :] - c) ** 2
        nearer = d2 < best[ya:yb, xa:xb]
        best[ya:yb, xa:xb][nearer] = d2[nearer]
        out[ya:yb, xa:xb][nearer] = value
    return out


class _Label:
    """The points of one image on its grid, `yx` uint8."""
    axes = "yx"
    dtype = np.dtype("uint8")
    voxel_size_nm = None        # the table has none, and the PNG's pHYs chunk is a print density (README)
    access = "plane"            # the one plane costs the table, read at open: any region is the whole of it

    def __init__(self, points: list[Point], grid: tuple[int, int], radius: int):
        self.shape = grid
        self._points, self._radius = points, radius
        self._plane: np.ndarray | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if self._plane is None:
            self._plane = _paint(self._points, *self.shape, self._radius)
        # a copy: the caller may write to it, the kept plane stays
        return np.array(self._plane[region.get("y", slice(None)), region.get("x", slice(None))])


def open_array(src: Source, io: IO) -> Array:
    image, classes, radius = src.params.get("image"), src.params.get("classes"), src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    urls = list(src.urls)
    if len(urls) != 2:
        raise ValueError(f"{NAME} reads a label from two urls, the points table and the one PNG whose grid its "
                         f"points are placed on (in either order); got {len(urls)}. The PNG itself is read by an "
                         "image snippet such as png-image")
    pngs = [u for u in urls if _start(io, u, len(PNG)) == PNG]
    if len(pngs) != 1:
        raise ValueError(f"{len(pngs)} of the two urls are PNGs (by their first bytes); exactly one must be, the "
                         "image whose grid the other file, the points table, is placed on")
    png_url = pngs[0]
    table_url = next(u for u in urls if u != png_url)
    col, rows = _table(_whole(io, table_url), table_url)
    if not rows:
        raise ValueError(f"{table_url}: the table has a header and no rows")
    if not isinstance(image, str) or not any(fields[col[IMAGE]] == image for _, fields in rows):
        raise ValueError(f"params.image must be the table's {IMAGE} value of the image that {png_url} is (the url "
                         f"need not carry the name), got {image!r}; {table_url} has {_images(col, rows)}")
    held = Counter(fields[col[CLASS]] for _, fields in rows)
    offered = ", ".join(f"{value!r} ({n} points)" for value, n in held.items())
    if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must list the class names, each once (at most 255), in the order of the "
                         f"label values 1, 2, ...: every value of the table's {CLASS} column, got {classes!r}; "
                         f"{table_url} holds {offered}")
    if unlisted := [value for value in held if value not in classes]:
        raise ValueError(f"params.classes {classes} does not list {unlisted}, which {table_url} has in its {CLASS} "
                         f"column; it holds {offered}. Name every one, in class id order")
    grid = _grid(_start(io, png_url, HEAD), png_url)
    return _Label(_points(col, rows, image, classes, grid, table_url, png_url), grid, radius)
