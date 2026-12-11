"""PNG images of one size, chosen by glob from the members of one zip, one image per z plane, or the boxes that
headerless CSV tables inside the same zip give for those images, filled on the same z stack.

The one url is the zip. A table (`params.tables`, members of the zip, by name or by pattern) has no header and one
row per box, `path,x1,y1,x2,y2,class`: `path` names an image by the end of its member name, folders included
(`datasets/nuclei/hmc/a.png` is the member `HAPPYData/datasets/nuclei/hmc/a.png`), `x1,y1,x2,y2` are the box's
left, top, right and bottom edges in that image's pixels. A row whose four edges are empty (`path,,,,,`) names an
image that has no box. The rows of an array's images may be spread over several tables (train, val, test).

`open_array` reads the zip's directory and the first 26 bytes of the first image, whose header gives every plane's
size; an array that takes tables reads them as well. `read` decodes the images it is asked for; a box plane
decodes nothing.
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

PNG = b"\x89PNG\r\n\x1a\n"
SAMPLES = {0: 1, 2: 3}                  # the IHDR colour types read: grey and RGB; 3 is a palette, 4 and 6 have alpha
DEPTHS = {8: np.dtype("uint8"), 16: np.dtype("uint16")}
CELLS = ("path", "x1", "y1", "x2", "y2", "class")       # a row's cells, in this order; the table has no header
MODES = ("instance", "semantic")
UNLISTED = ("background", "leave_out")
LABEL_DTYPE = np.dtype("uint16")
SHOWN = 40                              # folders or tables listed in an error
Header = tuple[int, int, int, np.dtype]                 # height, width, samples, dtype of a PNG
Row = tuple[str, str, list[str]]                        # where it is (table and line), the image's path, the 5 other cells
Box = tuple[int, int, int, int, int, float]             # left, right, top, bottom (pixels, end exclusive), id, area


class _Stack:
    """The images of one zip as z planes: what the image array and the box array share."""
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that whole image
    voxel_size_nm = None        # the tables give none, and a PNG's pHYs is a print density, not a pixel size

    def __init__(self, zf: ZipFile, url: str, names: list[str], header: Header):
        self._zf, self._url, self._names, self._header = zf, url, names, header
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
    def __init__(self, zf: ZipFile, url: str, names: list[str], header: Header):
        super().__init__(zf, url, names, header)
        height, width, samples, dtype = header
        self.dtype = dtype
        self.axes = "zyx" if samples == 1 else "zcyx"           # the samples of an RGB PNG (R, G, B) are c
        self.shape = (len(names), *(() if samples == 1 else (samples,)), height, width)

    def _build(self, k: int) -> np.ndarray:
        name = f"{self._url}::{self._names[k]}"
        data = self._zf.read(self._names[k])            # zipfile inflates the member and checks its CRC
        header = _header(data, name)
        if header != self._header:
            raise ValueError(f"{name} is a PNG of {_says(header)}, but the first image, {self._names[0]}, is "
                             f"{_says(self._header)}; nothing is padded or cropped, so every image of one array "
                             "has one size and kind. Narrow params.glob to the images of one size")
        height, width, samples, dtype = header
        img = np.asarray(imagecodecs.png_decode(data))
        if img.shape != (height, width, *(() if samples == 1 else (samples,))) or img.dtype != dtype:
            raise ValueError(f"{name} decodes as {img.dtype} {img.shape}, but its header says {_says(header)}: a "
                             "transparent colour (tRNS) adds an alpha sample, which this snippet does not read")
        return img if img.ndim == 2 else np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, zf: ZipFile, url: str, names: list[str], header: Header, boxes: list[list[Box]]):
        super().__init__(zf, url, names, header)
        self.shape = (len(names), header[0], header[1])         # the size of the first image, as the images'
        self._boxes = boxes                                     # per image, in table order

    def _build(self, k: int) -> np.ndarray:
        """The boxes of image k on zeros, each filled with its id; no image is decoded for it."""
        plane = np.zeros(self.shape[1:], self.dtype)
        # the largest first, so that a box inside another stays visible; boxes of one area in table order
        for left, right, top, bottom, value, _ in sorted(self._boxes[k], key=lambda b: -b[5]):
            plane[top:bottom, left:right] = value
        return plane


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when the server allows it, else staged whole."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url is the zip that holds the images and the tables") from None


def _header(data: bytes, name: str) -> Header:
    """Height, width, samples and dtype of the PNG that `data` starts (its first 26 bytes are enough)."""
    if data[:8] != PNG or len(data) < 26 or data[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (it starts {data[:8]!r}); this snippet reads PNG images only")
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    depth, colour = data[24], data[25]
    if colour not in SAMPLES or depth not in DEPTHS:
        raise ValueError(f"{name} is a PNG of colour type {colour} with {depth} bits a sample; this snippet reads "
                         "grey (colour type 0) and RGB (colour type 2) images of 8 or 16 bits, not a palette "
                         "(3) or images with alpha (4, 6)")
    return height, width, SAMPLES[colour], DEPTHS[depth]


def _says(header: Header) -> str:
    return f"{header[0]}x{header[1]} (height x width), {'grey' if header[2] == 1 else 'RGB'}, {header[3]}"


def _folders(names: list[str], ending: str) -> str:
    """The folders of the zip that hold members with this ending, with their counts: what a glob can choose."""
    count: dict[str, int] = {}
    for n in names:
        if n.lower().endswith(ending):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return f"the zip has no {ending} member"
    shown = sorted(count.items())[:SHOWN]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return f"the zip's {ending} members are in " + ", ".join(
        f"'{f + '/' if f else ''}' ({c} files)" for f, c in shown) + more


def _csvs(names: list[str]) -> str:
    found = sorted(n for n in names if n.lower().endswith(".csv"))
    more = f" and {len(found) - SHOWN} more" if len(found) > SHOWN else ""
    return f"the zip's .csv members are {found[:SHOWN]}{more}" if found else "the zip has no .csv member"


def _tables(members: list[str], patterns: object) -> list[str]:
    """The member names of the tables: each entry of params.tables a member's name or a pattern over the names."""
    if isinstance(patterns, str):
        patterns = [patterns]
    if not (isinstance(patterns, list) and patterns and all(isinstance(p, str) and p for p in patterns)):
        raise ValueError("params.tables must be the CSV tables of boxes inside the zip, a list of member names or "
                         f"patterns over them such as 'annotations/*_nuclei.csv', got {patterns!r}; {_csvs(members)}")
    found: list[str] = []
    for p in patterns:
        matched = [p] if p in members else sorted(n for n in members if fnmatchcase(n, p))
        if not matched:
            raise ValueError(f"params.tables: no member of the zip is named or matched by {p!r}; {_csvs(members)}")
        found += [n for n in matched if n not in found]
    return found


def _rows(zf: ZipFile, url: str, tables: list[str]) -> list[Row]:
    """Every row of the tables, in the tables' order."""
    rows: list[Row] = []
    for member in tables:
        table = f"{url}::{member}"
        try:
            text = zf.read(member).decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ValueError(f"{table} is not UTF-8 text ({e}); params.tables are the CSV tables of boxes") from None
        for line, row in enumerate(csv.reader(StringIO(text, newline="")), start=1):
            if not row:
                continue                        # a blank line
            if len(row) != len(CELLS):
                raise ValueError(f"{table} line {line}: {len(row)} cells, {row[:8]}; a table of boxes has no header "
                                 f"and {len(CELLS)} cells a row, {','.join(CELLS)}")
            rows.append((f"{table} line {line}", row[0].strip(), [c.strip() for c in row[1:]]))
    return rows


def _assign(rows: list[Row], names: list[str], tables: list[str]) -> list[list[Row] | None]:
    """The rows of each image, in table order; None for an image that no row names. A row's path names the image
    whose member name it is, or ends with it after a `/`."""
    index: dict[str, int] = {}                  # every end of a member name that starts a folder or the file: its image
    for k, n in enumerate(names):
        parts = n.split("/")
        for i in range(len(parts)):
            end = "/".join(parts[i:])
            index[end] = k if index.setdefault(end, k) == k else -1         # -1: the end of two images' names
    found: list[list[Row] | None] = [None] * len(names)
    missing: dict[str, int] = {}
    for row in rows:
        k = index.get(row[1])
        if k is None:
            missing[row[1]] = missing.get(row[1], 0) + 1
            continue
        if k < 0:
            raise ValueError(f"{row[0]}: {row[1]!r} is the end of the names of two images that params.glob matches, "
                             "so the row does not say which it means; anchor the glob at one folder")
        if found[k] is None:
            found[k] = []
        found[k].append(row)
    if missing:
        raise ValueError(f"{sum(missing.values())} rows of params.tables {tables} name {len(missing)} files that are "
                         f"not among the {len(names)} images params.glob matches, e.g. {sorted(missing)[:3]}; the "
                         f"images are named like {names[:2]}, and a row names one by the end of that name (the "
                         "table has no header: its first row is a box too). Every row must belong to an image of "
                         "the array: give the tables of the glob's own images")
    return found


def _boxes(rows: list[list[Row]], size: tuple[int, int], mode: str, classes: list[str] | None) -> list[list[Box]]:
    """The boxes of each image (z plane), each with the id it is filled with."""
    height, width = size
    found: dict[str, int] = {}
    cells: list[list[tuple[str, str, list[float]]]] = []
    for image in rows:
        cells.append([])
        for where, path, (*edges, cls) in image:
            if not any(edges):
                continue                        # `path,,,,,`: the row names an image that has no box
            try:
                values = [float(c) for c in edges]
                if not all(math.isfinite(v) for v in values):
                    raise ValueError
            except ValueError:
                raise ValueError(f"{where}: x1, y1, x2, y2 must be four finite numbers, or all four empty for an "
                                 f"image without a box, got {edges}; the table has no header and its rows are "
                                 f"{','.join(CELLS)}") from None
            x1, y1, x2, y2 = values
            if not (0 <= x1 <= x2 <= width and 0 <= y1 <= y2 <= height):
                raise ValueError(f"{where}: the box x {x1:g}..{x2:g}, y {y1:g}..{y2:g} of {path} is not a box on an "
                                 f"image of {height}x{width} (height x width, the first image's): x1 <= x2 and "
                                 "y1 <= y2 are edges in the pixels of the images params.glob matches, and nothing "
                                 "is clipped or put in order")
            found[cls] = found.get(cls, 0) + 1
            cells[-1].append((where, cls, values))
    offered = ", ".join(f"{c!r} ({n} boxes)" for c, n in sorted(found.items())) or "no box at all"
    if mode == "semantic":
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the tables' class values in id order "
                             f"(a box is filled with the 1-based position of its value). The tables have: {offered}")
        if unlisted := sorted(set(found) - set(classes)):
            raise ValueError(f"the class values {unlisted} of the tables are not in params.classes, so their boxes "
                             f"would have no id. The tables have: {offered}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box]] = []
    for image in cells:
        boxes.append([])
        for where, cls, (x1, y1, x2, y2) in image:
            value = ids[cls] if mode == "semantic" else len(boxes[-1]) + 1
            if value > np.iinfo(LABEL_DTYPE).max:
                raise ValueError(f"{where}: id {value} does not fit {LABEL_DTYPE}")
            # every pixel the box touches; a box without area (x1 = x2 or y1 = y2) touches none
            boxes[-1].append((math.floor(x1), math.ceil(x2), math.floor(y1), math.ceil(y2), value,
                              (x2 - x1) * (y2 - y1)))
    return boxes


def open_array(src: Source, io: IO) -> Array:
    glob, tables = src.params.get("glob"), src.params.get("tables")
    mode, classes, unlisted = src.params.get("boxes"), src.params.get("classes"), src.params.get("unlisted")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: one plain url, the zip that holds the images and the tables; the images go in "
                         f"params.glob and the tables, members of the same zip, in params.tables. Got {urls}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}: 'instance' fills each box with its "
                         "1-based number among its image's boxes, 'semantic' with the id of its class")
    if unlisted is not None and unlisted not in UNLISTED:
        raise ValueError(f"params.unlisted must be one of {UNLISTED}, got {unlisted!r}: an image that params.glob "
                         "matches and no row of the tables names is an all-background plane ('background', the "
                         "default) or no plane of the array ('leave_out')")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the boxes")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct class values (strings), got {classes!r}")
    zf = _open_zip(urls[0], io)
    members = [n for n in zf.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'datasets/nuclei/hmc/*.png', got "
                         f"{glob!r}; {_folders(members, '.png')}")
    names = sorted(n for n in members if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; {_folders(members, '.png')}")
    if tables is None and (mode is not None or unlisted == "leave_out"):
        raise ValueError("params.tables is required with params.boxes (a box array) and with unlisted: leave_out: "
                         f"the CSV tables of boxes inside the zip, as member names or patterns; {_csvs(members)}")
    rows: list[list[Row] | None] = [None] * len(names)
    if tables is not None:
        tables = _tables(members, tables)
        rows = _assign(_rows(zf, urls[0], tables), names, tables)
        if unlisted == "leave_out":
            names, rows = [n for n, r in zip(names, rows) if r is not None], [r for r in rows if r is not None]
            if not names:
                raise ValueError(f"the tables {tables} have no row, so unlisted: leave_out leaves no image")
    with zf.open(names[0]) as fh:       # the first bytes of the first image: its header, nothing decoded
        header = _header(fh.read(26), f"{urls[0]}::{names[0]}")
    if mode is None:
        return _Images(zf, urls[0], names, header)
    return _Boxes(zf, urls[0], names, header, _boxes([r or [] for r in rows], header[:2], mode, classes))
