"""8-bit RGB PNG images of differing height and width, or the YOLO box tables that belong to them, from zip
members chosen by glob (or an HTTP directory, or plain URLs), stacked along z, one image per plane on a canvas.

A YOLO box table is a text file with one row per box, `class x_center y_center width height`, the four numbers as
fractions of its image's width and height. A table belongs to the image with the same file name stem, in whatever
folder the two files are (`images/<stem>.png`, `labels/<stem>.txt`).

An array has one shape and the images differ in size, so every plane is `params.canvas` (height, width): an image
of h x w lies unchanged in the centre of its plane, its first row at (height - h) // 2 and its first column at
(width - w) // 2, with 0 around it, and the boxes of its table are filled on the same pixels.

The urls of a label array are the image urls of its raw, in the raw's order, plus the urls of the box tables (file
names ending `.txt`): z follows the images, so plane k of the labels is the table of image k of the raw.

`open_array` reads the listings and no file. Only where a param is missing does it look into the files, to say
what they offer: without `canvas`, the sizes in the headers of all the images; without `boxes` (or `classes`), the
class ids in all the tables. An image's size is in its PNG header alone, so one that does not fit the canvas is
found when its plane is read, and raises.
"""
import math
import re
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
TABLE_EXT = ".txt"          # a url whose file name ends so is a box table; every other url is an image
SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = 33                 # the bytes of a PNG up to the end of its IHDR chunk: signature, length, type, 13, CRC
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGBA"}     # PNG colour types
SHOWN = 12                  # how many file names or sizes an error lists

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)


def _bytes(io: IO, url: str) -> bytes:
    """A whole file."""
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _start(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file as a plane reads it: by range where the file can be, else from the file staged
    whole (which the raw plane of the same image needs anyway)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _peek(io: IO, urls: list[str], n: int) -> list[bytes]:
    """The first n bytes of each file (n < 0: all of it), for what the error of a missing param says of ALL the
    files. A deflated zip member is inflated here from the zip's own bytes, read by range (zipfile over io.open of
    the zip): that costs at most one block of io (1 MiB) per member, where staging the member costs it whole. A
    file that is no zip member, or whose zip cannot be read by range, is read as a plane reads it."""
    zips: dict[str, ZipFile | None] = {}
    out = []
    for url in urls:
        container, sep, member = url.partition("::")
        if sep and container not in zips:
            try:
                zips[container] = ZipFile(io.open(container))
            except NeedsFetch:
                zips[container] = None
        zf = zips.get(container) if sep else None
        if zf is not None:
            with zf.open(member) as f:
                out.append(f.read(n))
        else:
            out.append(_bytes(io, url) if n < 0 else _start(io, url, n))
    return out


def _name(url: str) -> str:
    """A file's name without its folders."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and its last extension: what pairs a box table with its image."""
    name = _name(url)
    return name.rpartition(".")[0] or name


def _folder(url: str) -> str:
    """The url up to and including the last separator before the file name ('...zip::a/b/', '...zip::', '.../')."""
    return url[:len(url) - len(_name(url))]


def _ihdr(data: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEADER bytes of a PNG; nothing is decoded."""
    if data[:8] != SIGNATURE:
        raise ValueError(f"{url}: not a PNG file (it starts {data[:8]!r}); every url whose file name does not end "
                         f"{TABLE_EXT} is taken as an image, and this snippet reads PNG images only")
    if len(data) < HEADER or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG file without an IHDR chunk at its start ({len(data)} bytes read)")
    return int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big"), data[24], data[25]


def _kind(depth: int, colour: int) -> str:
    return f"{depth}-bit {COLOURS.get(colour, f'colour type {colour}')}"


def _rgb_size(data: bytes, url: str) -> tuple[int, int]:
    """(height, width) of an 8-bit RGB PNG from its header; any other PNG raises."""
    ny, nx, depth, colour = _ihdr(data, url)
    if depth != 8 or colour not in (2, 6):
        raise ValueError(f"{url}: a {_kind(depth, colour)} PNG of {ny} x {nx} (height x width); this snippet reads "
                         "8-bit RGB PNGs (colour type 2, or 6 with an alpha that is 255 everywhere) as c = R, G, B")
    return ny, nx


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for a file without rows (an image without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows


def _edge(v: float) -> int:
    """The pixel boundary nearest to an edge given in pixels (halfway goes up, so a box keeps its width)."""
    return math.floor(v + 0.5)


def _paint(size: tuple[int, int], rows: list[Row], mode: str, n_classes: int | None, url: str) -> np.ndarray:
    """The boxes of one table filled on the grid of its image of `size` (height, width). A box's edges, (centre -+
    size / 2) * image size, are moved to the nearest pixel boundaries. instance: the box's 1-based number among
    the rows of its table; semantic: class id + 1. 0 is background. The largest box is painted first, so the
    smaller of two overlapping boxes is on top (of two with one area, the later row). A box that leaves the
    image, or that keeps no pixel, raises."""
    ny, nx = size
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        if n_classes is not None and cls >= n_classes:
            raise ValueError(f"{url}: box {i} has class id {cls}, but params.classes names the {n_classes} ids "
                             f"0..{n_classes - 1} only; it lists the class names in class id order from 0")
        value = i if mode == "instance" else cls + 1
        if value > 65535:
            raise ValueError(f"{url}: box {i} would get the id {value}, which exceeds uint16")
        x0, x1 = _edge((xc - w / 2) * nx), _edge((xc + w / 2) * nx)
        y0, y1 = _edge((yc - h / 2) * ny), _edge((yc + h / 2) * ny)
        if x0 < 0 or y0 < 0 or x1 > nx or y1 > ny:
            raise ValueError(f"{url}: box {i} (class {cls}) reaches outside its {nx}x{ny} (width x height) image: "
                             f"pixels x {x0}..{x1}, y {y0}..{y1}; its fractions may be of another grid")
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{url}: box {i} (class {cls}) has no pixel: x {x0}..{x1}, y {y0}..{y1} of its "
                             f"{nx}x{ny} (width x height) image")
        boxes.append((-(x1 - x0) * (y1 - y0), i, value, x0, y0, x1, y1))
    out = np.zeros(size, np.uint16)
    for _, _, value, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = value
    return out


class _Planes:
    """One image per z plane, each in the centre of a canvas. Images: axes zcyx (c = R, G, B), uint8. Box tables
    (`tables[k]` is the table of image k): axes zyx, uint16."""

    def __init__(self, io: IO, images: list[str], canvas: tuple[int, int], tables: list[str] | None,
                 mode: str | None, n_classes: int | None):
        self._io, self._images, self._canvas = io, images, canvas
        self._tables, self._mode, self._n_classes = tables, mode, n_classes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: a crop reads it more than once
        self.axes = "zcyx" if tables is None else "zyx"
        self.shape = (len(images),) + ((3,) if tables is None else ()) + canvas
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: a PNG is decoded whole
        self.voxel_size_nm = None       # a PNG's pHYs is a print density, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return np.array(self._plane(range(len(self._images))[z])[inner])    # IndexError out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (3, Y, X) or (Y, X) of the canvas."""
        if self._last is None or self._last[0] != k:
            self._last = (k, self._image(k) if self._tables is None else self._boxes(k))
        return self._last[1]

    def _size(self, header: bytes, url: str) -> tuple[int, int]:
        """(height, width) of image `url` from its header; an image that the canvas does not hold raises, before
        anything is decoded or painted."""
        ny, nx = _rgb_size(header, url)
        if ny > self._canvas[0] or nx > self._canvas[1]:
            raise ValueError(f"{url}: the image is {ny} x {nx} (height x width) and does not fit params.canvas "
                             f"{list(self._canvas)}; nothing is cropped, so the canvas must be at least the "
                             "largest height and the largest width among the array's images (a raw opened "
                             "without params.canvas states them), the same for a raw and its labels")
        return ny, nx

    def _placed(self, own: np.ndarray) -> np.ndarray:
        """`own`, an image's ([3,] h, w) pixels or ids, in the centre of a plane of the canvas, 0 around it."""
        (ny, nx), (canvas_y, canvas_x) = own.shape[-2:], self._canvas
        y0, x0 = (canvas_y - ny) // 2, (canvas_x - nx) // 2
        out = np.zeros(self.shape[1:], self.dtype)
        out[..., y0:y0 + ny, x0:x0 + nx] = own
        return out

    def _image(self, k: int) -> np.ndarray:
        url = self._images[k]
        data = _bytes(self._io, url)
        ny, nx = self._size(data[:HEADER], url)
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] == 4:
            if int(a[:, :, 3].min()) != 255:
                raise ValueError(f"{url}: an RGB PNG with transparency (its alpha goes down to "
                                 f"{int(a[:, :, 3].min())}); transparency is not a channel of the image, and "
                                 "nothing says what a transparent pixel shows")
            a = a[:, :, :3]
        if a.shape != (ny, nx, 3) or a.dtype != self.dtype:
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says 8-bit RGB of {ny} x {nx}")
        return self._placed(np.moveaxis(a, 2, 0))

    def _boxes(self, k: int) -> np.ndarray:
        table, url = self._tables[k], self._images[k]
        rows = _rows(_bytes(self._io, table), table)
        size = self._size(_start(self._io, url, HEADER), url)  # the table's fractions are of this image's size
        return self._placed(_paint(size, rows, self._mode, self._n_classes, table))


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str]]:
    """(image urls, box table urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching
    files, sorted by name; the urls stay in binding order."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    tables = [u for u in out if _name(u).lower().endswith(TABLE_EXT)]
    images = [u for u in out if not _name(u).lower().endswith(TABLE_EXT)]
    if not images:
        raise ValueError("the urls name no image: a label array's urls are the image urls of its raw, in the "
                         f"raw's order, and the urls of the {TABLE_EXT} box tables")
    return images, tables


def _folders(urls: list[str]) -> str:
    """The folders of the files with the number of files in each, for an error."""
    count: dict[str, int] = {}
    for url in urls:
        count[_folder(url)] = count.get(_folder(url), 0) + 1
    return ", ".join(f"{folder} ({n} files)" for folder, n in sorted(count.items())[:SHOWN])


def _pair(images: list[str], tables: list[str]) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have a table
    and every table an image, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in tables:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one file name stem, so "
                             "neither can be paired with an image by it. A label array takes the tables of one "
                             f"folder; the urls name tables in {_folders(tables)}")
    stems = [_stem(url) for url in images]
    if len(set(stems)) != len(stems):
        twice = sorted({s for s in stems if stems.count(s) > 1})[:SHOWN]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}; the urls name images in {_folders(images)}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(tables)} box tables have no image of the same file name stem "
                         f"among the {len(images)} image urls, e.g. {[_name(by_stem[s]) for s in extra[:SHOWN]]}; "
                         "a label array's urls are the image urls of its raw and the tables of those images")
    if missing := [u for u, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(images)} images have no {TABLE_EXT} box table of the same "
                         f"file name stem among the {len(tables)} tables, e.g. "
                         f"{[_name(u) for u in missing[:SHOWN]]}; this snippet reads no image without a table: "
                         "bind the images that have one")
    return [by_stem[s] for s in stems]


def _sizes_said(io: IO, images: list[str]) -> str:
    """What the headers of all the images say, for the error of a raw without a canvas."""
    headers = [_ihdr(data, url) for data, url in zip(_peek(io, images, HEADER), images)]
    count: dict[tuple[int, int], list[str]] = {}
    for (ny, nx, _, _), url in zip(headers, images):
        count.setdefault((ny, nx), []).append(_name(url))
    common = sorted(count.items(), key=lambda item: (-len(item[1]), item[0]))
    shown = ", ".join(f"{ny} x {nx} ({len(names)}, e.g. {names[0]!r})" for (ny, nx), names in common[:SHOWN])
    tall = max(range(len(images)), key=lambda k: headers[k][0])
    wide = max(range(len(images)), key=lambda k: headers[k][1])
    other = [f"{_name(url)!r} ({_kind(depth, colour)})" for (_, _, depth, colour), url in zip(headers, images)
             if depth != 8 or colour not in (2, 6)]
    return (f"The {len(images)} images have {len(count)} sizes (height x width): {shown}"
            f"{', ...' if len(common) > SHOWN else ''}. The tallest is {headers[tall][0]} x {headers[tall][1]} "
            f"({_name(images[tall])!r}), the widest {headers[wide][0]} x {headers[wide][1]} "
            f"({_name(images[wide])!r}), so [{headers[tall][0]}, {headers[wide][1]}] holds them all. An image "
            "much smaller than the canvas is mostly fill: urls that choose images of like size by name make one "
            "array each"
            + (f". {len(other)} of the images are not 8-bit RGB, which this snippet does not read: "
               f"{', '.join(other[:SHOWN])}" if other else ""))


def _tables_said(io: IO, tables: list[str]) -> str:
    """What all the tables hold, for the error of a label array without `boxes` or `classes`."""
    ids: dict[int, int] = {}
    per_table: dict[int, int] = {}
    for data, url in zip(_peek(io, tables, -1), tables):
        rows = _rows(data, url)
        per_table[len(rows)] = per_table.get(len(rows), 0) + 1
        for cls, *_ in rows:
            ids[cls] = ids.get(cls, 0) + 1
    rows_said = ", ".join(f"{n} row{'' if n == 1 else 's'} in {t} table{'' if t == 1 else 's'}"
                          for n, t in sorted(per_table.items())[:SHOWN])
    ids_said = ", ".join(f"{cls} ({n} row{'' if n == 1 else 's'})" for cls, n in sorted(ids.items())[:SHOWN])
    return (f"The {len(tables)} tables hold {sum(ids.values())} rows ({rows_said}"
            f"{', ...' if len(per_table) > SHOWN else ''}) with the class ids {ids_said or 'none'}"
            f"{', ...' if len(ids) > SHOWN else ''}. The class names are not in these files: they come from the "
            "dataset's description")


def _canvas(value: object, hint: str) -> tuple[int, int]:
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        return value[0], value[1]
    raise ValueError(f"params.canvas must be [height, width] in pixels, got {value!r}: the shape of every plane, "
                     "at least the largest height and the largest width among the array's images, each of which "
                     f"lies in the centre of its plane with 0 around it. {hint}")


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, count = src.params.get("boxes"), src.params.get("classes"), src.params.get("count")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    images, tables = _expand(src.urls, io)
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but the urls name {len(images)} images (in "
                         f"{_folders(images)})")
    if not tables:
        if boxes is not None or classes is not None:
            raise ValueError(f"the urls name no {TABLE_EXT} box table: params.boxes and params.classes belong to "
                             "a label array, whose urls are its raw's image urls and the box tables' urls")
        hint = _sizes_said(io, images) if src.params.get("canvas") is None else \
            "A raw opened without params.canvas states the sizes of its images"
        return _Planes(io, images, _canvas(src.params.get("canvas"), hint), None, None, None)
    paired = _pair(images, tables)
    if boxes is None:
        raise ValueError(f"the urls name {TABLE_EXT} box tables: set params.boxes, 'instance' (each box filled with "
                         "its 1-based number among the rows of its table) or 'semantic' (with its class id + 1, "
                         f"and params.classes the class names). {_tables_said(io, tables)}")
    if boxes == "semantic" and classes is None:
        raise ValueError("boxes: semantic needs params.classes, the class names in class id order from 0 (a box "
                         f"is filled with its class id + 1). {_tables_said(io, tables)}")
    canvas = _canvas(src.params.get("canvas"), "Give a label array the canvas of the raw it pairs with")
    return _Planes(io, images, canvas, paired, boxes, len(classes) if classes is not None else None)
