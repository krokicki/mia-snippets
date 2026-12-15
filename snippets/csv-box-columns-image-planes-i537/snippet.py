"""The boxes of a CSV table of one row per object, over many images, rasterised as a stack: one plane per image,
the planes in the order in which a raw array of one file per plane (and channel) has them.

A scikit-image regionprops table (`label, area, centroid-0, centroid-1, bbox-0, bbox-1, bbox-2, bbox-3, ...`)
keeps a box in four columns and names the image of a row in other columns (`dish` = the folder, `field_id` = the
position in the file name). The urls are the table and then the image files (the urls of the raw array). Of the
images only the names are read: `key` reads each file's plane from its name as the raw's snippet does, so the
planes are the raw's; `image_key` reads from the same name the parts that say which image it is, and `row_key`
reads the same parts from the cells of a row. Each row's box is filled on the plane of its image with a class id
(`boxes: semantic`) or an object number (`boxes: instance`); a plane without rows is background.

`open_array` reads the table whole and the names of the image files (a zip's directory); no image is opened.
"""
import csv
import math
import re
from collections import Counter
from io import StringIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                   # names, keys or values quoted in an error
BOX_MODES = ("instance", "semantic")
BINARY_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+", b"PK\x03\x04", b"\x89PNG")
Region = dict[str, int | slice]
Parts = tuple[str, ...]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a key is searched in: a zip member's name, folders included, or a plain file's whole url."""
    return _split(url)[1] or url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (Pos2 before Pos10), ties by the text itself. The order
    tiff-zip-channel-files-krokicki-104 gives its planes."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._x.tif`): named like the file it describes, and not an image."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if not n.endswith("/") and not _sidecar(n):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = count.get(folder, 0) + 1
    shown = [f"{folder!r} ({n} files)" for folder, n in sorted(count.items(), key=lambda kv: _natural(kv[0]))]
    return ", ".join(shown[:30]) + (f", ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _named(urls: list[str]) -> str:
    """What the image files are called, for an error: their names with the folder they lie in, each run of digits
    written N, with how many files have that form and one of them."""
    forms: dict[str, list[str]] = {}
    for u in urls:
        forms.setdefault(re.sub(r"\d+", "N", "/".join(_name(u).rsplit("/", 2)[-2:])), []).append(_name(u))
    shown = [f"{form!r} ({len(v)} files, e.g. {min(v, key=_natural)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _expand(urls: list[str], io: IO) -> list[str]:
    """The image files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also
    matches. A zip glob that matches nothing says what the zip holds."""
    out: dict[str, None] = {}
    for url in urls:
        container, member = _split(url)
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        try:
            found = io.expand(url)
        except ValueError as e:
            if not glob or container.endswith("/"):
                raise
            raise ValueError(f"the image urls: {e}; the zip has {_folders(io.list(container))}") from e
        kept = [u for u in found if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"the image urls: {url} matches only macOS sidecar files (__MACOSX/, ._name), which "
                             f"are not images; the zip has {_folders(io.list(container))}")
        out.update(dict.fromkeys(kept))
    return list(out)


def _expression(value: object, param: str, how: str, offer: str) -> re.Pattern:
    """A regular expression given as a param, compiled; `how` says what it is and `offer` what it is chosen from."""
    if value is None:
        raise ValueError(f"params.{param} is not set. It is {how}. {offer}")
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{param} must be {how}; got {value!r}. {offer}")
    try:
        return re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}. It is {how}") from None


def _part(text: str | None) -> str:
    """One part of an image's name as it is compared: the text without surrounding blanks, a group that matched
    nothing as '', and a part of digits only as its number (Pos01 and Pos1 are one position)."""
    text = (text or "").strip()
    return str(int(text)) if text.isascii() and text.isdigit() else text


def _planes(urls: list[str], key: re.Pattern) -> list[tuple[str, list[str]]]:
    """[(plane key, its files)] in plane order, as `key` reads the files' names: what the raw's snippet does with
    the same expression. A group the expression lacks gives the key ''. A file without a key, and two files of
    one plane and channel, raise as they do there."""
    grid: dict[str, dict[str, str]] = {}
    for url in urls:
        m = key.search(_name(url))
        z, c = ((m.groupdict().get(g) or "") if g in key.groupindex else "" for g in "zc") if m else (None, None)
        if m is None or any(g in key.groupindex and not k for g, k in (("z", z), ("c", c))):
            raise ValueError(f"params.key {key.pattern!r} reads no key from {_name(url)!r}, which the image urls "
                             "name. Narrow the urls' glob to the files of the raw array, or widen the expression. "
                             f"The {len(urls)} image files are called (digits written N): {_named(urls)}")
        other = grid.setdefault(z, {}).setdefault(c, url)
        if other != url:
            where = " and ".join(f"{n} {k!r}" for n, k in (("plane", z), ("channel", c)) if k)
            raise ValueError(f"params.key {key.pattern!r} reads {where or 'one plane'} from both {_name(other)!r} "
                             f"and {_name(url)!r}; a plane and channel is one file. Narrow the urls' glob, or "
                             "write an expression that tells the two apart")
    return [(z, list(grid[z].values())) for z in sorted(grid, key=_natural)]


def _images(planes: list[tuple[str, list[str]]], image_key: re.Pattern, urls: list[str]) -> dict[Parts, int]:
    """{the parts that name an image in the table: its plane index}. Every file of a plane (its channels) must
    give the same parts, and two planes must not."""
    names = list(image_key.groupindex)
    index: dict[Parts, int] = {}
    for i, (_, files) in enumerate(planes):
        found: dict[Parts, str] = {}
        for url in files:
            m = image_key.search(_name(url))
            if m is None:
                raise ValueError(f"params.image_key {image_key.pattern!r} matches nothing in {_name(url)!r}, which "
                                 f"the image urls name. The {len(urls)} image files are called (digits written N): "
                                 f"{_named(urls)}")
            found.setdefault(tuple(_part(m.group(n)) for n in names), url)
        if len(found) > 1:
            (a, ua), (b, ub) = list(found.items())[:2]
            raise ValueError(f"params.image_key {image_key.pattern!r} reads {dict(zip(names, a))} from "
                             f"{_name(ua)!r} and {dict(zip(names, b))} from {_name(ub)!r}, which params.key makes "
                             "one plane: the files of a plane are one image; leave the channel out of the groups")
        parts, url = next(iter(found.items()))
        if parts in index:
            raise ValueError(f"params.image_key {image_key.pattern!r} reads {dict(zip(names, parts))} from "
                             f"{_name(url)!r} and from {_name(planes[index[parts]][1][0])!r}, two planes: the "
                             "parts must tell every image apart; add a group for what differs")
        index[parts] = i
    return index


def _fetch_bytes(io: IO, url: str) -> bytes:
    """The whole file: read by range, or staged where ranges will not do (a deflated zip member)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _table(url: str, data: bytes, delimiter: str) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data[:4] in BINARY_MAGIC:
        raise ValueError(f"{url} is not a text table (it starts with {data[:4]!r}): the first url must be the CSV "
                         "table, the urls after it the image files")
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), delimiter=delimiter) if r]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a UTF-8 CSV table with delimiter {delimiter!r}: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row")
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: line {n} has {len(r)} cells, the header {len(rows[0])}; is "
                             f"params.delimiter {delimiter!r} right?")
    return [h.strip() for h in rows[0]], rows[1:]


def _columns(header: list[str], rows: list[list[str]]) -> str:
    """What the table offers a column param: its headers, each with the first row's cell."""
    shown = [f"{h!r} (e.g. {rows[0][i].strip()[:24]!r})" for i, h in enumerate(header)]
    return "the table's columns are " + ", ".join(shown[:80]) + (f", ... ({len(shown)} in all)" if len(shown) > 80
                                                                 else "")


def _values(rows: list[list[str]], at: int) -> str:
    """The values one column takes, most frequent first, each with its number of rows."""
    count = Counter(r[at].strip() for r in rows)
    shown = [f"{v[:40]!r} ({n} rows)" for v, n in count.most_common(12)]
    return ", ".join(shown) + (f", ... ({len(count)} distinct values)" if len(count) > 12 else "")


def _column(header: list[str], rows: list[list[str]], name: object, param: str, url: str) -> int:
    """The index of the column a param names; exactly one column must have that header."""
    if not isinstance(name, str) or header.count(name) != 1:
        raise ValueError(f"params.{param} names the column {name!r}, and {url} has "
                         f"{header.count(name) if isinstance(name, str) else 'no'} such column(s); "
                         f"{_columns(header, rows)}")
    return header.index(name)


def _number(cell: str, where: str) -> float:
    try:
        value = float(cell.strip())
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a number")
    return value


def _whole(cell: str, where: str) -> int:
    value = _number(cell, where)
    if value != int(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a whole number")
    return int(value)


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Stack:
    """Filled boxes on the planes of a stack, each plane a (ny, nx) grid. A pixel holds the value of the smallest
    box of its plane that covers it (boxes are painted largest first, table order breaking ties); 0 where none
    does."""
    voxel_size_nm = None        # a table of pixel boxes states no pixel size
    access = "plane"            # the boxes are in memory after open: a whole plane costs no more than a part of it

    def __init__(self, planes: list[tuple[np.ndarray, np.ndarray]], has_z: bool, shape: tuple[int, int],
                 dtype: np.dtype):
        self._planes = []       # per plane: rows of y0, x0, y1, x1 ([y0, y1) x [x0, x1)), and their values
        for boxes, values in planes:
            order = np.argsort(-(boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1]), kind="stable")
            self._planes.append((boxes[order], values[order]))
        self._grid, self.dtype = shape, dtype
        self.axes = ("z" if has_z else "") + "yx"
        self.shape = ((len(planes),) if has_z else ()) + shape

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        b, values = self._planes[z]
        for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
            by0, bx0, by1, bx1 = (int(v) for v in b[k])
            out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = values[k]
        return out

    def read(self, region: Region) -> np.ndarray:
        ny, nx = self._grid
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        # the planes asked for, as numpy selects them: an index out of range is an IndexError
        zi = np.arange(len(self._planes))[region.get("z", slice(None)) if "z" in self.axes else 0]
        planes = [self._plane(int(z), y0, y1, x0, x1)[yi][..., xi] for z in zi.ravel()]
        if zi.ndim == 0:
            return np.array(planes[0])
        if not planes:
            return np.zeros((0,) + np.zeros((y1 - y0, x1 - x0), self.dtype)[yi][..., xi].shape, self.dtype)
        return np.stack(planes)


def _row_key(value: object, names: list[str], header: list[str], rows: list[list[str]],
             url: str) -> list[tuple[int, str, re.Pattern]]:
    """params.row_key checked: [(column index, column, expression)], which together read every part `image_key`
    names, each from one column."""
    how = ("a mapping {column header: regular expression (Python re) that matches the column's whole cell}, with "
           "the named groups of params.image_key around the parts that name the row's image, e.g. {dish: "
           r"'(?P<dish>.+)', field_id: '(?:None|(?P<region>[A-Za-z]+))_(?P<field>\d+)'}")
    offer = f"params.image_key names the parts {names}, and {_columns(header, rows)}"
    if value is None:
        raise ValueError(f"params.row_key is not set. It is {how}. {offer}")
    if not (isinstance(value, dict) and value and all(isinstance(k, str) for k in value)):
        raise ValueError(f"params.row_key must be {how}; got {value!r}. {offer}")
    out, seen = [], {}
    for column, text in value.items():
        at = _column(header, rows, column, "row_key", url)
        expression = _expression(text, f"row_key[{column!r}]", "a regular expression matching the column's whole "
                                 "cell, with named groups of params.image_key", offer)
        for g in expression.groupindex:
            if g not in names or g in seen:
                raise ValueError(f"params.row_key[{column!r}] {text!r} has the group {g!r}, which "
                                 + (f"params.row_key[{seen[g]!r}] has as well: a part is read from one column"
                                    if g in seen else f"params.image_key does not have (its parts are {names})"))
            seen[g] = column
        out.append((at, column, expression))
    if missing := [n for n in names if n not in seen]:
        raise ValueError(f"params.row_key reads no {_some(missing)}: every part of params.image_key ({names}) must "
                         f"be read from a column of the row. It is {how}. {offer}")
    return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, class_column, classes = p.get("boxes"), p.get("class_column"), p.get("classes")
    id_column, count, delimiter = p.get("id_column"), p.get("count"), p.get("delimiter", ",")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {mode!r}: 'instance' fills each box with "
                         "an object number, 'semantic' with the class id of its params.class_column value")
    if not (isinstance(delimiter, str) and re.fullmatch(r"[^\r\n\"]", delimiter)):
        raise ValueError(f"params.delimiter must be the table's one-character cell delimiter, got {delimiter!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of rows of the table (without its header), got {count!r}")
    if mode == "semantic" and id_column is not None:
        raise ValueError("params.id_column applies to boxes: instance only")
    if mode == "instance" and (class_column is not None or classes is not None):
        raise ValueError("params.class_column and params.classes apply to boxes: semantic only")
    if len(src.urls) < 2:
        raise ValueError("csv-box-columns-image-planes-i537 reads the table (the first url) and then the image "
                         "files its rows are on (the urls of the raw array, e.g. <zip url>::<glob>), got "
                         f"{len(src.urls)} url(s)")
    table_url = src.urls[0]
    if any(ch in (_split(table_url)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the first url must be the one CSV table, not a glob: {table_url}")

    # the images: names only
    urls = _expand(list(src.urls[1:]), io)
    named = f"The {len(urls)} image files are called (digits written N): {_named(urls)}"
    key = _expression(p.get("key"), "key", "the `key` of the raw array's binding: a regular expression (Python re) "
                      "searched in each image file's name, with the group (?P<z>...) around the part that names "
                      "the plane and, where a plane has one file per channel, (?P<c>...) around the channel, e.g. "
                      r"(?P<z>[^/]+)_ch(?P<c>\d+)\.tif$", named)
    if not {"z", "c"} & set(key.groupindex):
        raise ValueError(f"params.key {key.pattern!r} has no group named z or c; it is the `key` of the raw "
                         f"array's binding. {named}")
    image_how = ("a regular expression (Python re) searched in each image file's name (a zip member's name with "
                 "its folders), with a named group around each part that names the image in the table, e.g. "
                 r"/(?P<dish>[^/]+)/[^/]*_(?P<region>[A-Za-z]*)Pos(?P<field>\d+)_EDF\d+_ch\d+\.tif$")
    image_key = _expression(p.get("image_key"), "image_key", image_how, named)
    names = list(image_key.groupindex)
    if not names:
        raise ValueError(f"params.image_key {image_key.pattern!r} has no named group. It is {image_how}. {named}")
    planes = _planes(urls, key)
    index = _images(planes, image_key, urls)

    # the table
    header, rows = _table(table_url, _fetch_bytes(io, table_url), delimiter)
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but {table_url} has {len(rows)} rows: the table is not the one "
                         "the binding was written for")
    row_key = _row_key(p.get("row_key"), names, header, rows, table_url)
    box_columns, shape_columns = p.get("box_columns"), p.get("shape_columns")
    if not (isinstance(box_columns, list) and len(box_columns) == 4 and len(set(map(str, box_columns))) == 4):
        raise ValueError("params.box_columns must be the headers of the four columns holding a box's first row, "
                         "first column, row after the last and column after the last, in that order (scikit-image "
                         f"regionprops: [bbox-0, bbox-1, bbox-2, bbox-3]), got {box_columns!r}; "
                         f"{_columns(header, rows)}")
    if not (isinstance(shape_columns, list) and len(shape_columns) == 2):
        raise ValueError("params.shape_columns must be the headers of the two columns holding the height and the "
                         f"width of a row's image in pixels (e.g. [img_h, img_w]), got {shape_columns!r}; "
                         f"{_columns(header, rows)}")
    at_box = [_column(header, rows, c, "box_columns", table_url) for c in box_columns]
    at_shape = [_column(header, rows, c, "shape_columns", table_url) for c in shape_columns]

    # the grid: the one image size every row states
    sizes = Counter((r[at_shape[0]].strip(), r[at_shape[1]].strip()) for r in rows)
    if len(sizes) != 1:
        raise ValueError(f"{table_url}: the rows state {len(sizes)} image sizes in {shape_columns} (height, width): "
                         + ", ".join(f"{h} x {w} ({n} rows)" for (h, w), n in sizes.most_common(SHOWN))
                         + "; the planes of one array have one size")
    shape = (_whole(rows[0][at_shape[0]], f"{table_url} line 2 column {shape_columns[0]}"),
             _whole(rows[0][at_shape[1]], f"{table_url} line 2 column {shape_columns[1]}"))
    if min(shape) < 1:
        raise ValueError(f"{table_url}: the rows state the image size {shape[0]} x {shape[1]} in {shape_columns}")

    # each row's image
    plane_of, unmatched = np.zeros(len(rows), np.int64), []
    for i, r in enumerate(rows):
        parts = dict.fromkeys(names, "")
        for at, column, expression in row_key:
            m = expression.fullmatch(r[at].strip())
            if m is None:
                raise ValueError(f"{table_url} line {i + 2}: params.row_key[{column!r}] {expression.pattern!r} does "
                                 f"not match the cell {r[at][:40]!r}; the column holds {_values(rows, at)}")
            parts.update({g: _part(m.group(g)) for g in expression.groupindex})
        z = index.get(tuple(parts.values()))
        if z is None:
            unmatched.append(f"line {i + 2} {parts}")
        plane_of[i] = -1 if z is None else z
    if unmatched:
        offered = [str(dict(zip(names, k))) for k in index]
        raise ValueError(f"{table_url}: {len(unmatched)} of the {len(rows)} rows name no image of the urls: "
                         f"{'; '.join(unmatched[:4])}{'; ...' if len(unmatched) > 4 else ''}. The {len(index)} "
                         f"images are, as params.image_key reads them: {'; '.join(offered[:SHOWN])}"
                         f"{'; ...' if len(offered) > SHOWN else ''}. A part of digits is compared as a number and "
                         "an unmatched group as ''. Every row must be on an image of the urls: give the urls of "
                         "the whole raw array, or correct image_key and row_key")

    # each row's box
    boxes = np.zeros((len(rows), 4), np.int64)
    for i, r in enumerate(rows):
        where = f"{table_url} line {i + 2} columns {box_columns}"
        y0, x0, y1, x1 = (_number(r[at], where) for at in at_box)
        box = math.floor(y0), math.floor(x0), math.ceil(y1), math.ceil(x1)   # every pixel a fractional box touches
        if not (0 <= box[0] < box[2] <= shape[0] and 0 <= box[1] < box[3] <= shape[1]):
            raise ValueError(f"{where}: the box rows {box[0]}..{box[2]}, columns {box[1]}..{box[3]} is empty or "
                             f"outside the {shape[0]} x {shape[1]} (height x width) image of {shape_columns}; "
                             "box_columns are first row, first column, row after the last, column after the last")
        boxes[i] = box

    # each row's value
    if mode == "semantic":
        if not (isinstance(classes, list) and 0 < len(classes) <= 255 and len(set(map(str, classes))) == len(classes)
                and all(isinstance(c, (str, int)) and not isinstance(c, bool) and str(c) == str(c).strip() != ""
                        for c in classes)):
            raise ValueError("params.classes must list the distinct values of params.class_column (strings or "
                             "whole numbers, at most 255) in class id order: a box is filled with the 1-based "
                             f"position of its row's value, got {classes!r}")
        at_class = _column(header, rows, class_column, "class_column", table_url)
        ids = {str(c): n for n, c in enumerate(classes, 1)}
        cells = [r[at_class].strip() for r in rows]
        if other := sorted({c for c in cells if c not in ids}):
            raise ValueError(f"{table_url}: column {class_column!r} holds {_some(other)}, which params.classes "
                             f"{classes!r} does not list; the column holds {_values(rows, at_class)}")
        values, dtype = np.array([ids[c] for c in cells], np.uint8), np.dtype("uint8")
    else:
        values, dtype = np.zeros(len(rows), np.uint32), np.dtype("uint32")
        if id_column is None:       # the row's number among the rows of its image, in table order
            seen = Counter()
            for i, z in enumerate(plane_of.tolist()):
                seen[z] += 1
                values[i] = seen[z]
        else:
            at_id, used = _column(header, rows, id_column, "id_column", table_url), {}
            for i, r in enumerate(rows):
                where = f"{table_url} line {i + 2} column {id_column!r}"
                value = _whole(r[at_id], where)
                if not 1 <= value <= np.iinfo(np.uint32).max:
                    raise ValueError(f"{where}: the id {value} is not in 1..{np.iinfo(np.uint32).max} (0 is "
                                     "background); leave params.id_column out to number the rows of each image")
                first = used.setdefault((int(plane_of[i]), value), i + 2)
                if first != i + 2:
                    raise ValueError(f"{where}: the id {value} is also the id of line {first}, a row of the same "
                                     "image; an id is one object. Leave params.id_column out to number the rows "
                                     "of each image, or name a column that is unique within an image")
                values[i] = value
    return _Stack([(boxes[plane_of == z], values[plane_of == z]) for z in range(len(planes))],
                  "z" in key.groupindex, shape, dtype)
