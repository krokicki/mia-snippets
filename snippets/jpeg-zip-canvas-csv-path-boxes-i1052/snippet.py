"""JPEG images of differing height and width, chosen by glob from the members of one zip, one image per z plane
on a canvas, or the boxes that a CSV table inside the same zip gives for those images, filled on the same planes.

The table (`params.table`, a member of the zip) is the annotation file of keras-retinanet: one row per box,
`path,x1,y1,x2,y2,class`, with or without a header line. `path` is wherever the image lay when the table was
written (`C:/Users/Timothy/Desktop/keras-retinanet/images/test/Subset_1_450x450_001.jpg`), so only its file name
says which member it is; the four numbers are the box's edges in that image's pixels. An array has one shape, so
every plane is `params.canvas` (height, width): an image's pixels sit unchanged in the centre of its plane, the
rest of the plane is 0, and its boxes are moved by the same offset. Nothing is cropped or resampled.

The one url is the zip. `open_array` reads the zip's directory, a box array its table, an image array its first
image; `read` decodes the images it is asked for. A box plane reads its image's frame header for the image's
size and decodes nothing.
"""
import csv
import re
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CELLS = ("path", "x1", "y1", "x2", "y2", "class")       # a row's six cells, by position
MODES = ("instance", "semantic")
UNLISTED = ("background", "leave_out")
LABEL_DTYPE = np.dtype("uint16")
ENDINGS = (".jpg", ".jpeg")
# the markers of a JPEG frame header (SOF0 to SOF15, without DHT, JPG and DAC, which share the range)
FRAME = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
Box = tuple[int, int, int, int, int, int]               # x1, y1, x2, y2, the id it is filled with, its table line
Row = tuple[int, str, tuple[int, int, int, int] | None, str]    # table line, path, edges (None: no box), class


class _Stack:
    """The images of one zip as z planes of `canvas`: what the image array and the box array share."""
    access = "plane"            # one file per z plane: any y/x region costs that whole member
    voxel_size_nm = None        # neither the table nor a JPEG gives one (JFIF density is a print size)

    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int]):
        self._zf, self._url, self._names, self._canvas = zf, url, names, canvas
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

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._names[k]}"

    def _origin(self, k: int, h: int, w: int) -> tuple[int, int]:
        """(row, column) of the top left pixel of image k, h x w, on its plane. Raises when it does not fit."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._name(k)}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped, so give a canvas that holds the largest image. Open "
                             "once without params.canvas and the error names the sizes of all the images")
        return (H - h) // 2, (W - w) // 2


class _Images(_Stack):
    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int]):
        super().__init__(zf, url, names, canvas)
        first = _decode(zf, names[0], self._name(0))
        self._ndim, self.dtype = first.ndim, np.dtype(first.dtype)      # every file must match both
        self.axes = "zyx" if first.ndim == 2 else "zcyx"                # the samples of a colour JPEG (R, G, B) are c
        self.shape = (len(names), *(() if first.ndim == 2 else (3,)), *canvas)
        self._last = (0, self._place(0, first))     # a first file larger than the canvas raises here, at open

    def _build(self, k: int) -> np.ndarray:
        return self._place(k, _decode(self._zf, self._names[k], self._name(k)))

    def _place(self, k: int, img: np.ndarray) -> np.ndarray:
        """`img`, the decoded image of file k, on a canvas of zeros: (Y, X), or (3, Y, X) with R, G, B as c."""
        if img.ndim != self._ndim or img.dtype != self.dtype:
            kinds = {2: "grey", 3: "colour"}
            raise ValueError(f"{self._name(k)}: a {kinds[img.ndim]} {img.dtype} image, but the first file, "
                             f"{self._names[0]}, is {kinds[self._ndim]} {self.dtype}; all files of one array must "
                             "agree. Narrow params.glob to the images of one kind")
        h, w = img.shape[:2]
        y, x = self._origin(k, h, w)
        plane = np.zeros(self.shape[1:], self.dtype)
        if img.ndim == 2:
            plane[y:y + h, x:x + w] = img
        else:
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
        return plane


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, zf: ZipFile, url: str, names: list[str], canvas: tuple[int, int], table: str,
                 boxes: list[list[Box]]):
        super().__init__(zf, url, names, canvas)
        self._table, self._boxes = table, boxes                     # boxes[k]: the boxes of image k, in table order
        self.shape = (len(names), *canvas)

    def _build(self, k: int) -> np.ndarray:
        """The boxes of image k on a canvas of zeros, each filled with its id where it lies on the image."""
        plane = np.zeros(self._canvas, self.dtype)
        if not self._boxes[k]:
            return plane                    # an image without a box: nothing to place, so nothing is read
        h, w = _size(self._zf, self._names[k], self._name(k))
        y0, x0 = self._origin(k, h, w)
        # the largest first, so that a box inside another stays visible; of two of one area the later row is on top
        for x1, y1, x2, y2, value, line in sorted(self._boxes[k], key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
            if x2 <= 0 or y2 <= 0 or x1 >= w or y1 >= h:
                raise ValueError(f"{self._table} line {line}: the box x {x1}..{x2}, y {y1}..{y2} lies outside "
                                 f"{self._name(k)}, which is {h}x{w} (height x width)")
            # a box may reach past the image's edge (an object cut by the frame): only its part on the image is filled
            plane[y0 + max(y1, 0):y0 + min(y2, h), x0 + max(x1, 0):x0 + min(x2, w)] = value
        return plane


def _member(zf: ZipFile, member: str, name: str) -> bytes:
    """The bytes of one member, inflated and CRC-checked by zipfile, which must be a JPEG."""
    data = zf.read(member)
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (it starts {data[:4]!r})")
    return data


def _decode(zf: ZipFile, member: str, name: str) -> np.ndarray:
    """The decoded image of one member as stored: (Y, X) or (Y, X, 3)."""
    a = np.asarray(imagecodecs.jpeg_decode(_member(zf, member, name)))
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name} decodes as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and three-sample "
                         "(Y, X, 3) JPEGs only")
    return a


def _frame(data: bytes) -> tuple[int, int] | None:
    """(height, width) as the frame header of a JPEG states them, found by walking its segments from the start;
    None when the walk meets something else before a frame header (bytes between two segments, a frame whose
    height a later DNL segment gives)."""
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:                  # a fill byte before a marker
            i += 1
            continue
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in FRAME:
            h, w = int.from_bytes(data[i + 5:i + 7], "big"), int.from_bytes(data[i + 7:i + 9], "big")
            return (h, w) if length >= 8 and i + 9 <= len(data) and h and w else None
        if marker < 0xC0 or 0xD0 <= marker <= 0xDA or length < 2:
            return None                     # no segment that comes before a frame header (0xDA starts the scan)
        i += 2 + length
    return None


def _size(zf: ZipFile, member: str, name: str) -> tuple[int, int]:
    """(height, width) of one member: its frame header's, or, where that is not found, the decoder's."""
    data = _member(zf, member, name)
    return _frame(data) or _decode(zf, member, name).shape[:2]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(zf: ZipFile) -> str:
    """The folders of a zip that hold .jpg/.jpeg members, with their counts: what `glob` can choose from."""
    count: dict[str, int] = {}
    for n in zf.namelist():
        if n.lower().endswith(ENDINGS):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "the zip has no .jpg or .jpeg member"
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return "the zip's JPEG members are in " + ", ".join(
        f"'{f + '/' if f else ''}*.jpg' ({c} files)" for f, c in shown) + more


def _tables(zf: ZipFile) -> str:
    found = sorted(n for n in zf.namelist() if n.lower().endswith(".csv"))
    more = f" and {len(found) - 20} more" if len(found) > 20 else ""
    return f"the zip's .csv members are {found[:20]}{more}" if found else "the zip has no .csv member"


def _measure(url: str, names: list[str], io: IO) -> str:
    """The sizes of the images, for the error of a missing canvas. Every image is read, so the zip is taken
    whole: one download instead of a range request for every megabyte of it."""
    zf = ZipFile(io.fetch(url))
    count: dict[tuple[int, int], int] = {}
    for n in names:
        size = _size(zf, n, f"{url}::{n}")
        count[size] = count.get(size, 0) + 1
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
    more = f" and {len(count) - len(shown)} more sizes" if len(count) > len(shown) else ""
    height, width = max(h for h, _ in count), max(w for _, w in count)
    return (f"the {len(names)} images are (height x width) "
            + ", ".join(f"{h}x{w} ({c} files)" for (h, w), c in shown) + more
            + f", so canvas: [{height}, {width}] is the smallest that holds every image")


def _whole(cell: str) -> int:
    """A cell that is a whole number, written as one ('150') or as a float ('150.0'). ValueError otherwise."""
    try:
        return int(cell)
    except ValueError:
        value = float(cell)
        if not value.is_integer():          # also inf and nan
            raise ValueError(cell) from None
        return int(value)


def _rows(text: str, table: str) -> tuple[list[Row], bool]:
    """The rows of a table, and whether its first line is a header."""
    rows: list[Row] = []
    header = False
    first = True
    for line, raw in enumerate(csv.reader(StringIO(text, newline="")), start=1):
        cells = [c.strip() for c in raw]
        if not any(cells):
            continue                        # a blank line
        if len(cells) != len(CELLS):
            raise ValueError(f"{table} line {line}: {len(cells)} cells, {cells[:8]}; a row is the six cells "
                             f"{','.join(CELLS)}, comma-separated")
        path, *edges, cls = cells
        opening, first = first, False
        if opening and [e.lower() for e in edges] == list(CELLS[1:5]):
            header = True                   # 'image_path,x1,y1,x2,y2,class_name': the cells of the rows below
            continue
        if not any(edges) and not cls:
            rows.append((line, path, None, ""))     # 'path,,,,,': an image without a box (keras-retinanet)
            continue
        try:
            x1, y1, x2, y2 = (_whole(e) for e in edges)
        except ValueError:
            what = ("the first line is neither a box nor a header whose second to fifth cells are x1,y1,x2,y2: "
                    "the cells are read by position, so a table of other columns is not this snippet's"
                    if opening else
                    "x1, y1, x2, y2 must be whole numbers of pixels (or all four and the class empty, for an "
                    "image without a box)")
            raise ValueError(f"{table} line {line}: {what}; got {cells}") from None
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"{table} line {line}: the box x {x1}..{x2}, y {y1}..{y2} of {path} is empty; x2 and "
                             "y2 must lie beyond x1 and y1 (the cells are path,x1,y1,x2,y2,class)")
        rows.append((line, path, (x1, y1, x2, y2), cls))
    return rows, header


def _assign(rows: list[Row], header: bool, table: str, names: list[str], mode: str | None,
            classes: list[str] | None) -> list[list[Box] | None]:
    """The boxes of every image (z plane) in table order, each with the id it is filled with; None for an image
    that no row names."""
    index: dict[str, int] = {}
    for k, n in enumerate(names):
        if index.setdefault(n.rpartition("/")[2], k) != k:
            raise ValueError(f"params.glob matches two members with the file name {n.rpartition('/')[2]!r} "
                             f"({names[index[n.rpartition('/')[2]]]} and {n}); the table names an image by its "
                             "file name alone, so anchor the glob at one folder")
    found: dict[str, int] = {}
    for _, _, edges, cls in rows:
        if edges is not None:
            found[cls] = found.get(cls, 0) + 1
    offered = ", ".join(f"{c!r} ({n} boxes)" for c, n in sorted(found.items())) or "no box"
    if mode == "semantic":
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the table's class values in id "
                             f"order (a box is filled with the 1-based position of its class). {table} has: {offered}")
        unlisted = sorted(set(found) - set(classes))
        if unlisted:
            raise ValueError(f"{table}: class values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. The table has: {offered}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box] | None] = [None for _ in names]
    missing: dict[str, int] = {}
    for line, path, edges, cls in rows:
        k = index.get(re.split(r"[/\\]", path)[-1])        # the file name: the folders are the authors' machine's
        if k is None:
            missing[path] = missing.get(path, 0) + 1
            continue
        of_image = boxes[k] = boxes[k] or []
        if edges is None:
            continue
        value = ids[cls] if mode == "semantic" else len(of_image) + 1
        if value > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{table} line {line}: id {value} does not fit {LABEL_DTYPE}")
        of_image.append((*edges, value, line))
    if missing:
        says = "has a header line" if header else "has no header: its first line is a row too"
        raise ValueError(f"{table}: {sum(missing.values())} of its {len(rows)} rows name {len(missing)} files that "
                         f"are not among the {len(names)} images params.glob matches, e.g. {sorted(missing)[:3]}; "
                         f"the images are named like {names[:3]}, and a row names one by its file name, whatever "
                         f"folders stand before it (the table {says}). Every row must belong to an image of the "
                         "array: give the glob of the table's own images")
    return boxes


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, canvas, table = src.params.get("glob"), src.params.get("canvas"), src.params.get("table")
    mode, classes, unlisted = src.params.get("boxes"), src.params.get("classes"), src.params.get("unlisted")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: one plain url, the zip that holds the images and the table; the images go in "
                         f"params.glob and the table, a member of the same zip, in params.table. Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}: 'instance' fills each box with its "
                         "1-based number among its image's boxes, 'semantic' with the id of its class")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the boxes")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct class values (strings), got {classes!r}")
    if unlisted is not None and unlisted not in UNLISTED:
        raise ValueError(f"params.unlisted must be one of {UNLISTED}, got {unlisted!r}: what becomes of an image "
                         "that params.glob matches and no row of params.table names")
    try:
        zf = _open_zip(urls[0], io)
    except BadZipFile as e:
        raise ValueError(f"{urls[0]} is not a zip ({e}); the url is the zip that holds the images and the "
                         "table") from None
    members = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.jpg', got {glob!r}; "
                         f"{_folders(zf)}")
    names = sorted(n for n in members if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; {_folders(zf)}")
    boxes: list[list[Box]] = []
    if table is None:
        if mode is not None or unlisted is not None:
            raise ValueError("params.table is required with params.boxes (a box array) and with params.unlisted: "
                             f"the member name of the CSV table of boxes; {_tables(zf)}")
    else:
        if not isinstance(table, str) or table not in members:
            raise ValueError(f"params.table must be the member name of the CSV table of boxes, got {table!r}; "
                             f"{_tables(zf)}")
        name = f"{urls[0]}::{table}"
        try:
            text = zf.read(table).decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ValueError(f"{name} is not UTF-8 text ({e}); params.table is the CSV table of boxes; "
                             f"{_tables(zf)}") from None
        found = _assign(*_rows(text, name), name, names, mode, classes)
        absent = [n for n, b in zip(names, found) if b is None]
        if absent and unlisted is None:
            raise ValueError(f"{name} names {len(names) - len(absent)} of the {len(names)} images params.glob "
                             f"matches; no row names the other {len(absent)}: "
                             f"{[n.rpartition('/')[2] for n in absent[:20]]}"
                             f"{f' and {len(absent) - 20} more' if len(absent) > 20 else ''}. params.unlisted must "
                             "say what they are: 'leave_out' takes them out of the array (the table says nothing "
                             "about them: look at them, they may show objects that nobody boxed), 'background' "
                             "keeps them as planes without a box (they are known to show no object). The image "
                             "array and its box array take the same glob, table and unlisted")
        if unlisted == "leave_out":
            names = [n for n, b in zip(names, found) if b is not None]
            if not names:
                raise ValueError(f"{name} has no row, so unlisted: leave_out leaves no image")
        boxes = [b or [] for b in found if b is not None or unlisted != "leave_out"]
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane, at least the largest height "
                         f"and the largest width among the images. Measured: {_measure(urls[0], names, io)}")
    if not (isinstance(canvas, list) and len(canvas) == 2 and all(_positive(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    size = (canvas[0], canvas[1])
    if mode is None:
        return _Images(zf, urls[0], names, size)
    return _Boxes(zf, urls[0], names, size, f"{urls[0]}::{table}", boxes)
