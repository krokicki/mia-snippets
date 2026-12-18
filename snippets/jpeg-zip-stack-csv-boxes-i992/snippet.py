"""The boxes that a CSV table inside a zip gives for the JPEG images beside it, where one row is the box of a whole
stack of images: the label array of images that `jpeg-zip-glob` reads from the same zip with the same glob.

The images are `<img_num>_<plane>.jpg`, the focal planes of one cell, and the table (`params.table`, a member of
the zip, in the folder of its images) has the header `img_num,rel_x,rel_y,cell_roi_w,cell_roi_h,label`: one row
per `img_num`, whose box and class hold for every image of that number. `rel_x`, `rel_y` is the top left corner of
the box and `cell_roi_w`, `cell_roi_h` its width and height, in whole pixels of the image; the part of a box that
lies outside the image is cut off.

The array has the planes `jpeg-zip-glob` has for the same url and glob, in the same order (the matching members
sorted by name as strings): zyx, or yx for a single match, uint16. A plane is its image's box filled with the
1-based position of the row's `label` in `params.classes` (`boxes: semantic`) or with the row's 1-based number among
the rows of its `img_num` (`boxes: instance`); an image without a row is all background.

`open_array` reads the zip's directory and the table and decodes the first image, whose size is every plane's;
`read` paints the planes it is asked for and fetches nothing.
"""
import csv
import math
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("img_num", "rel_x", "rel_y", "cell_roi_w", "cell_roi_h", "label")    # other columns are ignored
NUMBERS = COLUMNS[1:5]
MODES = ("instance", "semantic")
IMAGES = (".jpg", ".jpeg")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 5                       # the examples an error gives of each kind

Row = tuple[int, int, int, int, int, str]       # line of the table, rel_x, rel_y, cell_roi_w, cell_roi_h, label
Box = tuple[int, int, int, int, int]            # top, bottom, left, right (pixels, end exclusive), the id it gets
Region = dict[str, int | slice]


class _Boxes:
    """One plane per image, in the images' order, each the boxes of its image's `img_num`."""
    access = "plane"            # the cheapest unit there is: a plane is painted from the table, nothing is fetched
    voxel_size_nm = None        # neither the table nor the JPEGs give one
    dtype = LABEL_DTYPE

    def __init__(self, cell: np.ndarray, boxes: list[list[Box]], size: tuple[int, int]):
        self._cell, self._boxes, self._size = cell, boxes, size     # plane -> index into boxes, -1 without a row
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted: a stack's planes are the same
        self.axes = "zyx" if len(cell) > 1 else "yx"        # as jpeg-zip-glob: no z for a single image
        self.shape = ((len(cell),) if len(cell) > 1 else ()) + size

    def read(self, region: Region) -> np.ndarray:
        cut = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[cut].copy()
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._cell))[z])[cut].copy()      # IndexError out of range, like numpy
        planes = [self._plane(k)[cut] for k in range(len(self._cell))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0, *np.zeros(self._size, bool)[cut].shape), self.dtype)   # an empty z range, as numpy

    def _plane(self, k: int) -> np.ndarray:
        cell = int(self._cell[k])
        if self._last is None or self._last[0] != cell:
            plane = np.zeros(self._size, self.dtype)
            for top, bottom, left, right, value in (self._boxes[cell] if cell >= 0 else ()):
                plane[top:bottom, left:right] = value
            self._last = (cell, plane)
        return self._last[1]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it and staged whole when not (as jpeg-zip-glob)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url is the zip that holds the images and the table") from None


def _sidecar(name: str) -> bool:
    """A file macOS added when the zip was made (`__MACOSX/...`, `._name`): neither an image nor a table."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _image_folders(names: list[str]) -> str:
    """The folders of the zip that hold images, with their counts: what a glob can choose."""
    count: dict[str, int] = {}
    for n in names:
        if n.lower().endswith(IMAGES) and not _sidecar(n):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "the zip has no .jpg or .jpeg member"
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return "the zip's .jpg and .jpeg members are in " + ", ".join(
        f"'{f + '/' if f else ''}' ({c} files)" for f, c in shown) + more + " (__MACOSX/ and ._* files left out)"


def _tables(names: list[str]) -> str:
    found = sorted(n for n in names if n.lower().endswith(".csv") and not _sidecar(n))
    more = f" and {len(found) - 20} more" if len(found) > 20 else ""
    return f"the zip's .csv members are {found[:20]}{more}" if found else "the zip has no .csv member"


def _rows(data: bytes, where: str) -> dict[str, list[Row]]:
    """The table's rows by `img_num`, in table order."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{where} is not UTF-8 text ({e}); params.table is the CSV table of boxes") from None
    reader = csv.reader(StringIO(text, newline=""))
    header = [c.strip() for c in next(reader, [])]
    if any(header.count(c) != 1 for c in COLUMNS):
        raise ValueError(f"{where}: the header must name each of the columns {', '.join(COLUMNS)} once (one row per "
                         f"stack of images: its number, the top left corner, width and height of its box, and its "
                         f"class), but it is {header[:20]}")
    col = [header.index(c) for c in COLUMNS]
    found: dict[str, list[Row]] = {}
    for row in reader:
        line = reader.line_num
        if not any(c.strip() for c in row):
            continue                        # a blank line
        if len(row) != len(header):
            raise ValueError(f"{where} line {line}: {len(row)} cells under a header of {len(header)}")
        number, *cells, label = (row[c].strip() for c in col)
        if not number:
            raise ValueError(f"{where} line {line}: an empty img_num, so the row names no image")
        values = []
        for name, cell in zip(NUMBERS, cells):
            try:
                value = float(cell)
            except ValueError:
                value = math.nan
            if not value.is_integer():      # not a number, not finite, or a fraction
                raise ValueError(f"{where} line {line}: {name} is {cell!r}, not a whole number. The table counts "
                                 "whole pixels (a corner and a size); this snippet does not decide which pixels a "
                                 "fractional box covers")
            values.append(int(value))
        x, y, w, h = values
        if w <= 0 or h <= 0:
            raise ValueError(f"{where} line {line}: cell_roi_w {w} and cell_roi_h {h} (img_num {number}) are not "
                             "the width and height of a box: both must be at least 1")
        found.setdefault(number, []).append((line, x, y, w, h, label))
    return found


def _offered(rows: dict[str, list[Row]]) -> str:
    """The table's `label` values with their row counts, for an error: what `classes` has to name."""
    count: dict[str, int] = {}
    for of_number in rows.values():
        for row in of_number:
            count[row[5]] = count.get(row[5], 0) + 1
    return ", ".join(f"{c} ({n} rows)" for c, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))) or "no row"


def _paint_order(rows: list[Row], number: str, size: tuple[int, int], mode: str, ids: dict[str, int],
                 where: str) -> list[Box]:
    """The boxes of one `img_num` cut to the (height, width) of an image, in the order they are painted: the
    largest first, so that a box inside another stays visible, and of two equal ones the later row on top."""
    height, width = size
    found = []
    for n, (line, x, y, w, h, label) in enumerate(rows, start=1):
        top, bottom, left, right = max(y, 0), min(y + h, height), max(x, 0), min(x + w, width)
        if top >= bottom or left >= right:
            raise ValueError(f"{where} line {line}: the box of img_num {number} (rel_x {x}, rel_y {y}, cell_roi_w "
                             f"{w}, cell_roi_h {h}: columns {x}..{x + w - 1}, rows {y}..{y + h - 1}) has no pixel "
                             f"on an image of {height}x{width} (height x width, the first image's). A box that "
                             "reaches over the edge is cut there; one that lies outside is not a box of these "
                             "images, so the table belongs to images of another size or grid")
        value = ids[label] if mode == "semantic" else n
        if value > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{where} line {line}: id {value} does not fit {LABEL_DTYPE}")
        found.append((-(bottom - top) * (right - left), n, (top, bottom, left, right, value)))
    return [box for _, _, box in sorted(found)]


def _size(zf: ZipFile, url: str, member: str) -> tuple[int, int]:
    """(height, width) of one image, decoded."""
    data = zf.read(member)      # zipfile inflates the member and checks its CRC
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{url}::{member} is not a JPEG (it starts {data[:4]!r}); params.glob is the pattern of "
                         "the images, the one their jpeg-zip-glob array has")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim not in (2, 3):
        raise ValueError(f"{url}::{member} decodes as {a.dtype} {a.shape}, not as an image (Y, X) or (Y, X, samples)")
    return int(a.shape[0]), int(a.shape[1])


def open_array(src: Source, io: IO) -> Array:
    glob, table = src.params.get("glob"), src.params.get("table")
    mode, classes = src.params.get("boxes"), src.params.get("classes")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: one plain url, the zip that holds the images and the table; the images go in "
                         f"params.glob and the table in params.table. Got {urls}")
    url = urls[0]
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}: 'semantic' fills each box with the id "
                         "of its label, 'instance' with its 1-based number among the rows of its img_num")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows of an "
                             "img_num")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct label values (strings), got {classes!r}")
    zf = _open_zip(url, io)
    members = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be the member name pattern of the images, the one their jpeg-zip-glob "
                         f"array has, such as 'data/[0-9]*_[0-9].jpg', got {glob!r}; {_image_folders(members)}")
    names = sorted(n for n in members if fnmatchcase(n, glob))      # jpeg-zip-glob's planes, in its order
    if not names:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_image_folders(members)}")
    if not isinstance(table, str) or table not in members:
        raise ValueError(f"params.table must be the member name of the CSV table of boxes, got {table!r}; "
                         f"{_tables(members)}")
    where = f"{url}::{table}"
    rows = _rows(zf.read(table), where)

    # which row an image has: the table names an image by number alone, so it is the table of its own folder
    folder = table.rpartition("/")[0]
    outside = [n for n in names if n.rpartition("/")[0] != folder]
    if outside:
        raise ValueError(f"params.glob {glob!r} matches {len(outside)} members outside the folder of params.table, "
                         f"'{folder + '/' if folder else ''}', e.g. {outside[:SHOWN]}. A row names its images by "
                         "img_num alone, <img_num>_<plane>.jpg in the folder of the table, so the images of "
                         "another folder (which has a table of its own, or none) are another array: anchor the "
                         f"glob at the table's folder, or name that folder's table; {_tables(members)}")
    numbers: dict[str, int] = {}
    cell = np.full(len(names), -1, np.int32)
    for k, n in enumerate(names):
        number, _, plane = n.rpartition("/")[2].rpartition(".")[0].rpartition("_")
        if not number or not (plane.isascii() and plane.isdigit()):
            raise ValueError(f"{url}::{n}: params.glob matches a member whose name is not <img_num>_<plane>.jpg (a "
                             "number of the table's img_num column, an underscore and the number of the focal "
                             "plane), so it has no row to take its box from. Narrow the glob to the images")
        if number in rows:
            cell[k] = numbers.setdefault(number, len(numbers))
    if not numbers:
        raise ValueError(f"{where}: none of the {len(names)} images params.glob matches has a row. The images are "
                         f"numbered (the part of the file name before the last underscore) like "
                         f"{sorted({n.rpartition('/')[2].rpartition('_')[0] for n in names[:50]})[:SHOWN]} and the "
                         f"table's img_num values are like {list(rows)[:SHOWN]} ({len(rows)} values), compared as "
                         "written. This is not the table of these images")

    if mode is None:
        raise ValueError(f"params.boxes is required: one of {MODES}. 'semantic' fills each box with the 1-based "
                         "position of its label in params.classes, 'instance' with its 1-based number among the "
                         f"rows of its img_num. {where} has the label values: {_offered(rows)}")
    if mode == "semantic":
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the table's label values in id "
                             f"order (a box is filled with the 1-based position of its value). {where} has: "
                             f"{_offered(rows)}")
        used = {row[5] for of_number in rows.values() for row in of_number}
        unlisted = sorted(used - set(classes))
        if unlisted:
            raise ValueError(f"{where}: label values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. The table has: {_offered(rows)}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    size = _size(zf, url, names[0])
    # every row is checked, also one without an image among the glob's: a table that does not fit says so at open
    painted = {number: _paint_order(of_number, number, size, mode, ids, where) for number, of_number in rows.items()}
    return _Boxes(cell, [painted[number] for number in numbers], size)
