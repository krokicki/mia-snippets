"""JPEG images of one size, chosen by glob from the members of one zip, one image per z plane, or the boxes that
a CSV table inside the same zip gives for those images, filled on the same planes.

The table (`params.table`, a member of the zip) has one row per box under a header that names the columns
`img_name`, `class_id`, `xmin`, `xmax`, `ymin`, `ymax` (other columns, such as an unnamed row index, are
ignored): `img_name` is the file name of an image, without its folder, `class_id` the box's class, and the two x
and the two y values the box's edges in that image's pixels, in either order.

The table and the zip need not cover each other. A row whose image is not among the array's images is left out.
An image that no row names is left out of the array or kept as a plane without a box, as `params.unlisted`
says.

The one url is the zip. `open_array` reads the zip's directory and the first image, whose size is every plane's,
and the table when one is given; `read` fetches and decodes the images it is asked for. A box plane reads nothing.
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

IMAGE, CLASS = "img_name", "class_id"
EDGES = ("xmin", "xmax", "ymin", "ymax")
COLUMNS = (IMAGE, CLASS, *EDGES)                # the columns the header must name; others are ignored
MODES = ("instance", "semantic")
UNLISTED = ("leave_out", "background")
LABEL_DTYPE = np.dtype("uint16")
ENDINGS = (".jpg", ".jpeg")
Row = tuple[int, str, str, list[str]]           # table line, img_name, class_id, the four edge cells
Box = tuple[int, int, int, int, int, float]     # left, right, top, bottom (pixels, end exclusive), its id, its area


class _Zip:
    """The zip at the binding's url: its members by name, each read as one whole file."""

    def __init__(self, url: str, io: IO):
        self.url, self._io = url, io
        self._whole: ZipFile | None = None      # the zip staged whole, where the server gives no ranges
        try:
            try:
                names = io.list(url)
            except NeedsFetch:                  # a server without Range: no member can be asked for alone
                self._whole = ZipFile(io.fetch(url))
                names = self._whole.namelist()
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the url is the zip that holds the images and the "
                             "table") from None
        self.names = [n for n in names if not n.endswith("/")]

    def read(self, member: str) -> bytes:
        """The member's bytes, inflated and CRC-checked. One request, the member's header and data together; the
        dataset cache keeps the member, so a later job reads it without the network."""
        if self._whole is not None:
            return self._whole.read(member)
        return self._io.fetch(f"{self.url}::{member}").read_bytes()


class _Stack:
    """The images of one zip as z planes: what the image array and the box array share."""
    access = "plane"            # one file per z plane: any y/x region costs that whole member
    voxel_size_nm = None        # neither the table nor a JPEG gives one (JFIF density is a print size)

    def __init__(self, zf: _Zip, names: list[str]):
        self._zf, self._names = zf, names
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._names))[z])[idx])   # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    def __init__(self, zf: _Zip, names: list[str], first: np.ndarray):
        super().__init__(zf, names)
        self._first = first.shape                               # (Y, X) or (Y, X, 3): every image's
        self.dtype = np.dtype(first.dtype)
        self.axes = "zyx" if first.ndim == 2 else "zcyx"        # the samples of a colour JPEG (R, G, B) are c
        self.shape = (len(names), *(() if first.ndim == 2 else (3,)), *first.shape[:2])
        self._last = (0, self._place(0, first))

    def _build(self, k: int) -> np.ndarray:
        return self._place(k, _decode(self._zf, self._names[k]))

    def _place(self, k: int, img: np.ndarray) -> np.ndarray:
        if img.shape != self._first or img.dtype != self.dtype:
            raise ValueError(f"{self._zf.url}::{self._names[k]} decodes as {img.dtype} {img.shape}, but the first "
                             f"image, {self._names[0]}, as {self.dtype} {self._first} (height, width, samples); "
                             "nothing is padded or cropped, so every image of one array has one size. Narrow "
                             "params.glob to the images of one size")
        return img if img.ndim == 2 else np.moveaxis(img, 2, 0)


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, zf: _Zip, names: list[str], size: tuple[int, int], boxes: list[list[Box]]):
        super().__init__(zf, names)
        self.shape = (len(names), *size)        # the size of the first image, as the images'
        self._boxes = boxes                     # per image, in table order

    def _build(self, k: int) -> np.ndarray:
        """The boxes of image k on zeros, each filled with its id; no image is read for it."""
        plane = np.zeros(self.shape[1:], self.dtype)
        # the largest first, so that a box inside another stays visible; of two of one area the later row is on top
        for left, right, top, bottom, value, _ in sorted(self._boxes[k], key=lambda b: -b[5]):
            plane[top:bottom, left:right] = value
        return plane


def _decode(zf: _Zip, member: str) -> np.ndarray:
    """The decoded image of one member as stored: (Y, X) or (Y, X, 3)."""
    data = zf.read(member)
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{zf.url}::{member} is not a JPEG (it starts {data[:4]!r})")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{zf.url}::{member} decodes as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and "
                         "three-sample (Y, X, 3) JPEGs only")
    return a


def _some(items: list[str], limit: int = 20) -> str:
    """The first `limit` of a list, and how many more there are."""
    return f"{items[:limit]}" + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _folders(zf: _Zip) -> str:
    """The folders of the zip that hold .jpg/.jpeg members, with their counts: what `glob` can choose from."""
    count: dict[str, int] = {}
    for n in zf.names:
        if n.lower().endswith(ENDINGS):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "the zip has no .jpg or .jpeg member"
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return "the zip's JPEG members are in " + ", ".join(
        f"'{f + '/' if f else ''}' ({c} files)" for f, c in shown) + more


def _tables(zf: _Zip) -> str:
    found = sorted(n for n in zf.names if n.lower().endswith(".csv"))
    return f"the zip's .csv members are {_some(found)}" if found else "the zip has no .csv member"


def _rows(zf: _Zip, member: str) -> list[Row]:
    """The table's rows: for each its line, the image it names, its class and its four edge cells."""
    table = f"{zf.url}::{member}"
    try:
        text = zf.read(member).decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{table} is not UTF-8 text ({e}); params.table is the CSV table of boxes; "
                         f"{_tables(zf)}") from None
    lines = list(csv.reader(StringIO(text, newline="")))
    header = [c.strip() for c in lines[0]] if lines else []
    if any(header.count(c) != 1 for c in COLUMNS):
        example = lines[1] if len(lines) > 1 else []
        shown = ", ".join(f"{c!r}" + (f" (e.g. {example[i].strip()!r})" if i < len(example) else "")
                          for i, c in enumerate(header[:20]))
        raise ValueError(f"{table}: this snippet reads a table of one box per row whose header names each of the "
                         f"columns {', '.join(COLUMNS)} once ({IMAGE} the image's file name, the x pair and the y "
                         f"pair the box's edges in pixels); this table's columns are {shown or 'none: it is empty'}")
    col = [header.index(c) for c in COLUMNS]
    rows: list[Row] = []
    for line, cells in enumerate(lines[1:], start=2):
        if not any(c.strip() for c in cells):
            continue                            # a blank line
        if len(cells) != len(header):
            raise ValueError(f"{table} line {line}: {len(cells)} cells under a header of {len(header)}")
        name, cls, *edges = (cells[c].strip() for c in col)
        rows.append((line, name, cls, edges))
    return rows


def _boxes(rows: list[Row], table: str, names: list[str], size: tuple[int, int], mode: str,
           classes: list[str] | None) -> list[list[Box]]:
    """The boxes of every image (z plane) in table order, each with the id it is filled with. Rows of other
    images are passed over."""
    height, width = size
    index = {n.rpartition("/")[2]: k for k, n in enumerate(names)}
    mine = [r for r in rows if r[1] in index]
    found: dict[str, int] = {}
    for _, _, cls, _ in mine:
        found[cls] = found.get(cls, 0) + 1
    offered = ", ".join(f"{c!r} ({n} boxes)" for c, n in sorted(found.items()))
    if mode == "semantic":
        if classes is None:
            raise ValueError(f"params.classes is required with boxes: semantic: the table's {CLASS} values in id "
                             "order (a box is filled with the 1-based position of its value). On the array's "
                             f"images {table} has: {offered}")
        unlisted = sorted(set(found) - set(classes))
        if unlisted:
            raise ValueError(f"{table}: {CLASS} values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. On the array's images the table has: {offered}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box]] = [[] for _ in names]
    for line, name, cls, edges in mine:
        of_image = boxes[index[name]]
        try:
            x1, x2, y1, y2 = (float(c) for c in edges)
            if not all(math.isfinite(v) for v in (x1, x2, y1, y2)):
                raise ValueError
        except ValueError:
            raise ValueError(f"{table} line {line}: {', '.join(EDGES)} must be finite numbers, got "
                             f"{edges}") from None
        # the two x and the two y are the box's edges in either order (a rectangle dragged leftwards or upwards)
        x1, x2, y1, y2 = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
        if not (0 <= x1 and x2 <= width and 0 <= y1 and y2 <= height):
            raise ValueError(f"{table} line {line}: the box x {x1:g}..{x2:g}, y {y1:g}..{y2:g} of {name} does not "
                             f"lie on an image of {height}x{width} (height x width, the first image's); the "
                             "table's numbers are pixels of the images params.glob matches, and nothing is clipped")
        value = ids[cls] if mode == "semantic" else len(of_image) + 1
        if value > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{table} line {line}: id {value} does not fit {LABEL_DTYPE}")
        # every pixel the box touches; a box without area (xmin = xmax or ymin = ymax) touches none
        of_image.append((math.floor(x1), math.ceil(x2), math.floor(y1), math.ceil(y2), value, (x2 - x1) * (y2 - y1)))
    return boxes


def _listed(rows: list[Row], table: str, names: list[str], unlisted: str | None) -> list[str]:
    """The array's images: those `glob` matches, without the ones no row names when `unlisted` is 'leave_out'."""
    index: dict[str, str] = {}
    for n in names:
        if index.setdefault(n.rpartition("/")[2], n) != n:
            raise ValueError(f"params.glob matches two members with the file name {n.rpartition('/')[2]!r} "
                             f"({index[n.rpartition('/')[2]]} and {n}); the table names an image by its file "
                             "name alone, so narrow the glob to folders whose file names differ")
    named = {name for _, name, _, _ in rows}
    elsewhere = sorted(named - set(index))
    apart = (f" {sum(r[1] not in index for r in rows)} of the table's {len(rows)} rows name {len(elsewhere)} "
             f"files that are not among these images, e.g. {elsewhere[:5]}; they are left out."
             if elsewhere else "")
    if not named & set(index):
        raise ValueError(f"{table}: none of its {len(rows)} rows names one of the {len(names)} images params.glob "
                         f"matches, so the array would have no box. The rows name files like {elsewhere[:5]} and "
                         f"the images are named like {sorted(index)[:5]}: a row names an image by its file name, "
                         "without a folder. Give the glob of the table's images")
    absent = [n for b, n in index.items() if b not in named]    # in member-name order, as `names`
    if absent and unlisted is None:
        raise ValueError(f"{table} names {len(names) - len(absent)} of the {len(names)} images params.glob "
                         f"matches; no row names the other {len(absent)}: "
                         f"{_some([n.rpartition('/')[2] for n in absent])}. params.unlisted must say what they "
                         "are: 'leave_out' takes them out of the array (the table says nothing about them: look "
                         "at them, they may show objects that nobody boxed), 'background' keeps them as planes "
                         "without a box (they are known to show no object). The image array and its box array "
                         f"take the same glob, table and unlisted.{apart}")
    if unlisted != "leave_out":
        return names
    left_out = set(absent)
    return [n for n in names if n not in left_out]


def open_array(src: Source, io: IO) -> Array:
    glob, table = src.params.get("glob"), src.params.get("table")
    mode, classes, unlisted = src.params.get("boxes"), src.params.get("classes"), src.params.get("unlisted")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: one plain url, the zip that holds the images and the table; the images go in "
                         f"params.glob and the table, a member of the same zip, in params.table. Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}: 'instance' fills each box with its "
                         f"1-based number among its image's rows, 'semantic' with the id of its {CLASS}")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows")
        if not (isinstance(classes, list) and classes
                and all(isinstance(c, (str, int)) and not isinstance(c, bool) for c in classes)):
            raise ValueError(f"params.classes must be a list of the table's {CLASS} values, such as "
                             f"['0', '1', '2', '3'], got {classes!r}")
        classes = [str(c).strip() for c in classes]         # a cell is text: 0 and '0' name the same value
        if "" in classes or len(set(classes)) != len(classes):
            raise ValueError(f"params.classes must be distinct, non-empty {CLASS} values, got {classes!r}")
    if unlisted is not None and unlisted not in UNLISTED:
        raise ValueError(f"params.unlisted must be one of {UNLISTED}, got {unlisted!r}: what becomes of an image "
                         "that params.glob matches and no row of params.table names")
    zf = _Zip(urls[0], io)
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.jpg', got {glob!r}; "
                         f"{_folders(zf)}")
    names = sorted(n for n in zf.names if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; {_folders(zf)}")
    rows: list[Row] = []
    name = f"{urls[0]}::{table}"
    if table is None:
        if mode is not None or unlisted is not None:
            raise ValueError("params.table is required with params.boxes (a box array) and with params.unlisted: "
                             f"the member name of the CSV table of boxes; {_tables(zf)}")
    else:
        if not isinstance(table, str) or table not in zf.names:
            raise ValueError(f"params.table must be the member name of the CSV table of boxes, got {table!r}; "
                             f"{_tables(zf)}")
        rows = _rows(zf, table)
        names = _listed(rows, name, names, unlisted)
    first = _decode(zf, names[0])       # its size is every plane's
    if mode is None:
        return _Images(zf, names, first)
    return _Boxes(zf, names, first.shape[:2], _boxes(rows, name, names, first.shape[:2], mode, classes))
