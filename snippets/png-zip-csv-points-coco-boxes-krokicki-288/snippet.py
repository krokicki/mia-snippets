"""RGB PNG images chosen by a pattern from the members of one zip, one image per z plane (`zcyx`); or, as a label on
the same planes (`zyx`, uint16), either the points of one CSV table per image (`params.points`) or the boxes that
MS COCO JSON files of the zip hold for those images (`params.boxes`).

A points table has a header row and one row per point; `params.x` and `params.y` name the columns that hold the
pixel column and row, counted from 0. It belongs to the image of the same file name without folders and extension
(`annotations/im209.csv` to `images/im209.png`). A COCO image entry belongs to the image whose file name is its
`file_name`; its `bbox` entries are [x, y, width, height] in pixels.

`params.ids` says what a mark holds: `instance`, the 1-based number of the point among its table's rows, or of the
box among its image's annotations; or `semantic`, the class of the point (the position of its `class_column` value
in `classes`, from 1) or the `category_id` of the box. 0 is background.

`open_array` reads the zip's directory, the header (IHDR) of the first image and, for a label, the tables or the
JSON files. `read` inflates and decodes the image of each plane it is asked for; a label plane is painted from the
annotations held in memory.
"""
import csv
import json
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "png-zip-csv-points-coco-boxes-krokicki-288"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
WHOLE = re.compile(r"[+-]?\d{1,9}", re.ASCII)
SHOWN = 60                  # folders, columns or values listed in an error before it is cut
TOP = 65535                 # the largest value of a label (uint16)
LABEL_ONLY = ("x", "y", "ids", "class_column", "classes", "radius")
POINTS_ONLY = ("x", "y", "class_column", "classes", "radius")

Marks = tuple[np.ndarray, ...]      # points: (column, row, value); boxes: (y0, y1, x0, x1, value) in painting order


def _leaf(member: str) -> str:
    return member.rpartition("/")[2]


def _stem(member: str) -> str:
    """A member's file name without its folders and its extension: what joins a points table to its image."""
    leaf = _leaf(member)
    return leaf.rpartition(".")[0] or leaf


def _some(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern: its folders, with the number and the extensions of the files directly in each."""
    count: dict[str, Counter] = {}
    for n in names:
        folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
        leaf = _leaf(n)
        count.setdefault(folder, Counter())["." + leaf.rpartition(".")[2] if "." in leaf else "no extension"] += 1
    return _some([f"{folder} ({', '.join(f'{k} {ext}' for ext, k in sorted(exts.items()))})"
                  for folder, exts in sorted(count.items())])


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        f = open(io.fetch(url), "rb")
    return ZipFile(f), f


def _ihdr(head: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the start of a PNG; 8 and 16 bit RGB and RGBA images are read."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big"), head[24], \
        head[25]
    if kind not in (2, 6) or depth not in (8, 16) or not (width and height):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG of {width}x{height} "
                         f"pixels; {NAME} reads 8 and 16 bit RGB PNGs, with or without alpha")
    return height, width, depth


def _glob(params: dict, key: str, example: str) -> str | None:
    value = params.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError(f"params.{key} must be a member name pattern such as {example!r}, got {value!r}")
    return value


def _images(z: ZipFile, url: str, params: dict) -> tuple[list[str], list[str]]:
    """The image members of the array, one per plane, in the order of their names; and the zip's file names."""
    images, count = _glob(params, "images", "data/images/*.png"), params.get("count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    names = [n for n in z.namelist() if not n.endswith("/")]
    if images is None:
        raise ValueError("params.images is required: the member name pattern of the images, such as "
                         f"'data/images/*.png'; {url} has {_folders(names)}")
    members = sorted(n for n in names if fnmatchcase(n, images))
    if not members:
        raise ValueError(f"no member of {url} matches params.images {images!r}; the zip has {_folders(names)}")
    by_stem: dict[str, str] = {}
    for member in members:
        other = by_stem.setdefault(_stem(member), member)
        if other != member:
            raise ValueError(f"params.images {images!r} matches two files named {_stem(member)!r}, {other} and "
                             f"{member}; an annotation belongs to the image of its name, so the pattern must choose "
                             "the images of one folder")
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count}, but params.images {images!r} matches {len(members)} images, "
                         f"{members[0]} to {members[-1]}")
    return members, names


def _table(data: bytes, name: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """A CSV table as its header (the column names) and its rows, each with the number of its line."""
    try:
        reader = csv.reader(StringIO(data.decode("utf-8-sig"), newline=""))
        rows = [(reader.line_num, row) for row in reader if any(field.strip() for field in row)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{name} is not read as a CSV table in UTF-8: {e}") from None
    if not rows:
        raise ValueError(f"{name} is empty: a points table starts with a header row that names its columns")
    header = [field.strip() for field in rows[0][1]]
    for line, row in rows[1:]:
        if len(row) != len(header):
            raise ValueError(f"{name} line {line}: {len(row)} fields, but the header names {len(header)} columns "
                             f"({_some(header)})")
    return header, rows[1:]


def _column(header: list[str], key: str, wanted: object, name: str, what: str) -> int:
    """The index of the column that params.<key> names; the error lists the columns the table has."""
    if not isinstance(wanted, str) or header.count(wanted) != 1:
        raise ValueError(f"params.{key} must name {what}, got {wanted!r}; {name} has the columns {_some(header)}"
                         + (f", {wanted!r} {header.count(wanted)} times" if isinstance(wanted, str)
                            and wanted in header else ""))
    return header.index(wanted)


def _points(z: ZipFile, url: str, names: list[str], members: list[str], h: int, w: int, params: dict) -> list[Marks]:
    """The points of every image, read from the one table that params.points matches for it."""
    points, ids, classes = _glob(params, "points", "data/annotations/*.csv"), params["ids"], params.get("classes")
    x, y = params.get("x"), params.get("y")
    files: dict[str, list[str]] = {}
    for n in sorted(names):
        if fnmatchcase(n, points):
            files.setdefault(_stem(n), []).append(n)
    if not files:
        raise ValueError(f"no member of {url} matches params.points {points!r}; the zip has {_folders(names)}")
    matched = f"it matches files in {_folders([n for group in files.values() for n in group])}"
    if without := [m for m in members if _stem(m) not in files]:
        raise ValueError(f"{len(without)} of the array's {len(members)} images have no points table under "
                         f"params.points {points!r}, e.g. {url}::{without[0]} ({matched}). A table belongs to the "
                         "image of its file name without extension; choose with params.images the images that "
                         "have one, in the raw as well")
    if several := [m for m in members if len(files[_stem(m)]) > 1]:
        raise ValueError(f"{len(several)} of the array's {len(members)} images have several points tables under "
                         f"params.points {points!r}, e.g. {', '.join(files[_stem(several[0])])}; a label is one "
                         f"table per image, so narrow the pattern to one folder ({matched})")
    semantic = ids == "semantic"
    if not semantic and (params.get("class_column") is not None or classes is not None):
        raise ValueError("params.class_column and params.classes belong to ids: semantic; with ids: instance a "
                         "point holds its number among its table's rows")
    if semantic and classes is not None and not (
            isinstance(classes, list) and 0 < len(classes) <= TOP and len(set(map(str, classes))) == len(classes)
            and all(isinstance(c, str) for c in classes)):
        raise ValueError("params.classes must list the values of the class column as text, each once, in the "
                         f"order of their class ids from 1, e.g. ['S', 'S_i']; got {classes!r}")
    out: list[Marks] = []
    held: Counter = Counter()
    for member in members:
        name = f"{url}::{files[_stem(member)][0]}"
        header, rows = _table(z.read(files[_stem(member)][0]), name)
        if x is None or y is None or x == y:
            raise ValueError("params.x and params.y are required with params.points and name two columns, that of "
                             f"a point's pixel column and that of its pixel row; got x: {x!r}, y: {y!r}, and {name} "
                             f"has the columns {_some(header)}")
        xi = _column(header, "x", x, name, "the column that holds a point's pixel column")
        yi = _column(header, "y", y, name, "the column that holds a point's pixel row")
        ci = _column(header, "class_column", params.get("class_column"), name,
                     "the column that holds a point's class (needed with ids: semantic)") if semantic else None
        if len(rows) > TOP:
            raise ValueError(f"{name} has {len(rows)} points; a label plane numbers at most {TOP}")
        xy = np.zeros((len(rows), 2), np.int64)
        values = np.arange(1, len(rows) + 1, dtype=np.uint16)
        for k, (line, row) in enumerate(rows):
            for axis, i in enumerate((xi, yi)):
                if WHOLE.fullmatch(row[i].strip()) is None:
                    raise ValueError(f"{name} line {line}: {header[i]} is {row[i]!r}, not a whole number of pixels")
                xy[k, axis] = int(row[i])
            if ci is not None:
                held[row[ci].strip()] += 1
                values[k] = classes.index(row[ci].strip()) + 1 if classes and row[ci].strip() in classes else 0
        outside = np.flatnonzero((xy[:, 0] < 0) | (xy[:, 0] >= w) | (xy[:, 1] < 0) | (xy[:, 1] >= h))
        if outside.size:
            line = rows[int(outside[0])][0]
            raise ValueError(f"{name}: {outside.size} of its {len(rows)} points lie outside the image of {h}x{w} "
                             f"pixels (height x width), the first on line {line}: {header[xi]}="
                             f"{int(xy[outside[0], 0])} {header[yi]}={int(xy[outside[0], 1])}. The columns are "
                             "not pixels of this image counted from 0")
        out.append((xy[:, 0], xy[:, 1], values))
    if semantic and (classes is None or set(held) - set(classes)):
        offered = ", ".join(f"{value!r} ({n} points)" for value, n in sorted(held.items())[:SHOWN])
        raise ValueError(f"params.classes must list every value of the column {params['class_column']!r}, in the "
                         f"order of their class ids from 1; got {classes!r}, and the {len(members)} tables hold "
                         f"{len(held)} values: {offered}")
    return out


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _boxes(z: ZipFile, url: str, names: list[str], members: list[str], h: int, w: int, params: dict) -> list[Marks]:
    """The boxes of every image, from the COCO JSON files that params.boxes matches: (y0, y1, x0, x1, value) of
    each box, cut at the image's edge, the largest first (the order in which they are painted)."""
    boxes, semantic = _glob(params, "boxes", "data/splits/*.json"), params["ids"] == "semantic"
    files = sorted(n for n in names if fnmatchcase(n, boxes))
    if not files:
        raise ValueError(f"no member of {url} matches params.boxes {boxes!r}; the zip has {_folders(names)}")
    plane = {_leaf(m): k for k, m in enumerate(members)}
    source: dict[int, str] = {}                     # plane -> the file whose images[] has its entry
    found: list[list[tuple[float, float, float, float, int]]] = [[] for _ in members]     # x, y, width, height, value
    offered: list[str] = []
    for member in files:
        name = f"{url}::{member}"
        try:
            doc = json.loads(z.read(member).decode("utf-8-sig"))
        except ValueError as e:
            raise ValueError(f"{name} is not read as JSON: {e}") from None
        if not (isinstance(doc, dict) and isinstance(doc.get("images"), list)
                and isinstance(doc.get("annotations"), list)):
            keys = _some(sorted(map(str, doc))) if isinstance(doc, dict) else type(doc).__name__
            raise ValueError(f"{name} is not a COCO JSON, an object with the lists 'images' and 'annotations' "
                             f"(it has: {keys}); params.boxes {boxes!r} matches {_some(files)}")
        entries = [e for e in doc["images"] if isinstance(e, dict) and isinstance(e.get("file_name"), str)]
        offered += [e["file_name"] for e in entries]
        used = Counter(e.get("id") for e in entries if _whole(e.get("id")))
        cats = {c["id"]: str(c.get("name")) for c in doc.get("categories") or []
                if isinstance(c, dict) and _whole(c.get("id"))}
        of_id: dict[int, int] = {}                  # an image id of this file -> its plane
        for e in entries:
            k = plane.get(_leaf(e["file_name"]))
            if k is None:
                continue                            # an image that params.images does not choose
            if k in source:
                raise ValueError(f"{url}::{members[k]} has several images[] entries with file_name "
                                 f"{e['file_name']!r} under params.boxes {boxes!r}, in {source[k]} and {name}; "
                                 "a label is one entry per image, so narrow the pattern")
            if not _whole(e.get("id")) or used[e["id"]] != 1:
                raise ValueError(f"{name}: the images[] entry of {e['file_name']!r} has the id {e.get('id')!r}, "
                                 "which is not a whole number that one entry alone has; its annotations cannot be "
                                 "told")
            if (e.get("height"), e.get("width")) != (h, w):
                raise ValueError(f"{name}: the images[] entry of {e['file_name']!r} says {e.get('height')!r}x"
                                 f"{e.get('width')!r} pixels (height x width), but {url}::{members[0]} is {h}x{w}; "
                                 "the boxes are not on this image's grid")
            source[k], of_id[e["id"]] = name, k
        for a in doc["annotations"]:
            image = a.get("image_id") if isinstance(a, dict) else None
            if not _whole(image) or image not in of_id:
                continue                            # the box of an image that is not in the array, or of none
            k, bbox = of_id[image], a.get("bbox")
            where = f"{name}: annotation {a.get('id')!r} of {_leaf(members[k])}"
            if not (isinstance(bbox, list) and len(bbox) == 4 and all(_number(v) for v in bbox)):
                raise ValueError(f"{where} has the bbox {str(bbox)[:80]}, not four numbers [x, y, width, height]")
            if bbox[2] < 0 or bbox[3] < 0:
                raise ValueError(f"{where} has the bbox {bbox} with a negative width or height: the numbers are "
                                 f"not COCO's [x, y, width, height], which is all {NAME} reads")
            value = len(found[k]) + 1
            if semantic:
                value = a.get("category_id")
                if not _whole(value) or value not in cats or not 0 < value <= TOP:
                    raise ValueError(f"{where} has the category_id {value!r}, which with ids: semantic must be an "
                                     f"id from 1 to {TOP} of the file's categories[]: "
                                     f"{_some([f'{i} {n!r}' for i, n in sorted(cats.items())]) or 'it has none'}")
            elif value > TOP:
                raise ValueError(f"{where}: the image has more than {TOP} boxes, the most a label plane numbers")
            found[k].append((bbox[0], bbox[1], bbox[2], bbox[3], value))
    if without := [m for k, m in enumerate(members) if k not in source]:
        raise ValueError(f"{len(without)} of the array's {len(members)} images have no images[] entry under "
                         f"params.boxes {boxes!r}, e.g. {url}::{without[0]}: an entry belongs to the image whose "
                         f"file name is its file_name. The pattern matches {_some(files)}, which name "
                         f"{len(offered)} images, e.g. {_some(sorted(offered)[:3])}")
    out: list[Marks] = []
    for rows in found:
        b = np.array(rows, np.float64).reshape(-1, 5)
        order = np.argsort(-(b[:, 2] * b[:, 3]), kind="stable")       # largest first; of equals, the earlier first
        b = b[order][(b[order, 2] > 0) & (b[order, 3] > 0)]           # a box without width or height has no pixel
        out.append((np.clip(np.floor(b[:, 1]), 0, h).astype(np.int64), np.clip(np.ceil(b[:, 1] + b[:, 3]), 0, h)
                    .astype(np.int64), np.clip(np.floor(b[:, 0]), 0, w).astype(np.int64),
                    np.clip(np.ceil(b[:, 0] + b[:, 2]), 0, w).astype(np.int64), b[:, 4].astype(np.uint16)))
    return out


def _paint_points(marks: Marks, h: int, w: int, radius: int) -> np.ndarray:
    """One plane: 0, and a point's value at its pixel, or on every pixel within `radius` of it that has no nearer
    point. Of two points equally near (so also of two in one pixel) the one earlier in the table is kept."""
    cols, rows, values = marks
    out = np.zeros((h, w), np.uint16)
    if radius == 0:
        flat, first = np.unique(rows * w + cols, return_index=True)     # the first row of each pixel
        out.flat[flat] = values[first]
        return out
    best = np.full((h, w), radius * radius + 1, np.int32)       # squared distance to the nearest point so far
    for c, r, v in zip(cols.tolist(), rows.tolist(), values.tolist()):      # in table order: only a nearer replaces
        ya, yb, xa, xb = max(r - radius, 0), min(r + radius + 1, h), max(c - radius, 0), min(c + radius + 1, w)
        d2 = (np.arange(ya, yb)[:, None] - r) ** 2 + (np.arange(xa, xb)[None, :] - c) ** 2
        nearer = d2 < best[ya:yb, xa:xb]
        best[ya:yb, xa:xb][nearer] = d2[nearer]
        out[ya:yb, xa:xb][nearer] = v
    return out


def _paint_boxes(marks: Marks, h: int, w: int) -> np.ndarray:
    """One plane: 0, and each box filled with its value, in the order given (so a smaller box lies on a larger)."""
    out = np.zeros((h, w), np.uint16)
    for y0, y1, x0, x1, v in zip(*(m.tolist() for m in marks)):
        out[y0:y1, x0:x1] = v
    return out


class _Stack:
    """One image per z plane: its red, green and blue samples (`zcyx`), or its annotations painted on its grid
    (`zyx`). The last plane made is kept, so the patches and c planes of one image cost one decoding."""
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that whole image
    voxel_size_nm = None        # the files state no pixel size of the specimen (README: Voxel size)

    def __init__(self, z: ZipFile, url: str, members: list[str], size: tuple[int, int, int],
                 marks: list[Marks] | None, boxes: bool, radius: int):
        self._z, self._url, self._members, self._marks, self._boxes, self._radius = z, url, members, marks, boxes, \
            radius
        h, w, depth = size
        if marks is None:
            self.axes, self.shape = "zcyx", (len(members), 3, h, w)
            self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        else:
            self.axes, self.shape, self.dtype = "zyx", (len(members), h, w), np.dtype("uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[idx].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            h, w = self.shape[-2:]
            if self._marks is None:
                plane = self._image(k)
            elif self._boxes:
                plane = _paint_boxes(self._marks[k], h, w)
            else:
                plane = _paint_points(self._marks[k], h, w, self._radius)
            self._last = (k, plane)
        return self._last[1]

    def _image(self, k: int) -> np.ndarray:
        """Image k decoded, as (3, height, width): its colour samples as stored, without the alpha sample."""
        name = f"{self._url}::{self._members[k]}"
        data = self._z.read(self._members[k])       # zipfile inflates the member and checks its CRC
        if data[:8] != PNG:
            raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim != 3 or a.shape[2] not in (3, 4) or a.dtype != self.dtype or a.shape[:2] != self.shape[-2:]:
            raise ValueError(f"{name} decoded as {a.dtype} {list(a.shape)} (height, width, samples), but the array "
                             f"is {self.dtype} RGB of {list(self.shape[-2:])} (height, width), the first image's; "
                             "all images of one array must have one size and bit depth")
        return np.ascontiguousarray(np.moveaxis(a[:, :, :3], 2, 0))


def _form(params: dict) -> str:
    """Which array the params ask for, 'raw', 'points' or 'boxes'; a param of another form raises."""
    points, boxes, ids, radius = params.get("points"), params.get("boxes"), params.get("ids"), params.get("radius")
    if points is not None and boxes is not None:
        raise ValueError("params.points and params.boxes are two labels: bind one entry with each")
    if points is None and boxes is None:
        if given := [k for k in LABEL_ONLY if params.get(k) is not None]:
            raise ValueError(f"params.{', params.'.join(given)} belong to a label, which params.points (the pattern "
                             "of the points tables, one per image) or params.boxes (the pattern of the COCO JSON "
                             "files) selects; without either the images are read")
        return "raw"
    if ids not in ("instance", "semantic"):
        raise ValueError(f"params.ids is required for a label, got {ids!r}: 'instance' marks a point with its "
                         "number among its table's rows and a box with its number among its image's annotations, "
                         "from 1; 'semantic' marks a point with the class id of its class_column value (its "
                         "position in params.classes, from 1) and a box with its category_id")
    if boxes is not None and (given := [k for k in POINTS_ONLY if params.get(k) is not None]):
        raise ValueError(f"params.{', params.'.join(given)} belong to params.points; a box is read from its "
                         "annotation's bbox and filled")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 1000):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to 1000, got {radius!r}")
    return "points" if points is not None else "boxes"


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one zip, got {len(src.urls)} urls; the patterns for the files inside it go "
                         "in params.images, params.points and params.boxes")
    url = src.urls[0]
    inner = url[max(url.find("/", url.find("://") + 3), 0):].partition("::")[2]     # the zip inside an outer zip
    if "::" in inner or any(ch in inner for ch in "*?["):
        raise ValueError(f"{url}: the url names the zip that holds the images (a plain url, or one zip inside "
                         "another as <outer zip>::<member>); the patterns for the files inside it go in "
                         "params.images, params.points and params.boxes")
    form = _form(params)
    z, f = _open_zip(url, io)
    try:
        members, names = _images(z, url, params)
        with z.open(members[0]) as first:
            h, w, depth = _ihdr(first.read(HEAD), f"{url}::{members[0]}")
        marks = None
        if form != "raw":
            marks = (_points if form == "points" else _boxes)(z, url, names, members, h, w, params)
        return _Stack(z, url, members, (h, w, depth), marks, form == "boxes", params.get("radius") or 0)
    except BaseException:
        z.close()
        f.close()
        raise
