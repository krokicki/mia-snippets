"""8-bit JPEG images among the members of a zip, or the YOLO box tables beside them, chosen through the deposit's
CSV table of images: the images of one `Resolution` value, one image per z plane.

The urls are the files and the table. Every url is expanded (`io.expand`, so a zip's members are given as globs,
`<zip>::<folder>/*.jpg` and `<zip>::<folder>/*.txt`), and a file named `*.jpg` or `*.jpeg` is an image, one named
`*.txt` a box table. The one url left over is the table of images, whatever it is called: a host that serves
files by number (`https://ndownloader.figshare.com/files/42094881`) gives it no name to go by.

The images differ in height, width and pixel size, in no order the file names show. The table (a CSV with a
header row and the columns FileName, Witdh, Heigth and Resolution, spelt as the deposit spells them) says which
image is which: `params.resolution` picks the rows of one Resolution, pixels per a fixed length, which in the
table are images of one width and height. A binding has one raw (and one label array) per Resolution value.

An image keeps its samples: a colour JPEG is three `c` planes. A YOLO box table is a text file with one row per
box, `class x_center y_center width height`, the four numbers as fractions of the image width and height. It
becomes a label plane on its image's grid, the height and width its table row gives, with every box filled: by its
1-based row number (`boxes: instance`) or by its class id + 1 (`boxes: semantic`). A box that reaches past the
image edge, as the boxes of objects cut by the border do, is cut to the image, however far it reaches. The label
planes need no image: an image that is not the size its row says raises when the raw reads it.

`open_array` reads the table, the listing its globs need (a zip's directory) and the first file of the array (an
image's header, or a box table); `read` gets the files of the planes it is asked for, one zip member each.
"""
import csv
import math
import re
from io import StringIO

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
IMAGE_EXTS = (".jpg", ".jpeg")      # a file `<FileName><one of these>` (in any case) is the image of a row
BOXES_EXT = ".txt"                  # and `<FileName>.txt` is its box table; the url that is neither is the table
TABLE_MAX = 64 << 20                # bytes: a longer file is not read as the table of images (the zip, given whole)
# the table's columns, by lower-cased header: the deposit's spellings first, then the words they stand for
COLUMNS = {"name": ("filename",), "width": ("witdh", "width"), "height": ("heigth", "height"),
           "resolution": ("resolution",)}
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
UNTURNED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1
SHOWN = 20              # how many choices or offending files an error lists

Entry = tuple[str, int, int, int]                   # FileName, width, height, Resolution of one table row
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _file_name(url: str) -> str:
    return url.rpartition("::")[2].rpartition("/")[2]


def _entries(data: bytes, url: str) -> list[Entry]:
    """The table's rows, in file order. The file may start with a UTF-8 byte order mark (the deposit's does)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not UTF-8 text, so not the CSV table of images") from None
    lines = [r for r in csv.reader(StringIO(text, newline="")) if any(f.strip() for f in r)]
    if not lines:
        raise ValueError(f"{url}: an empty table")
    header = [f.strip().lower() for f in lines[0]]
    at: dict[str, int] = {}
    for key, spellings in COLUMNS.items():
        found = [header.index(s) for s in spellings if s in header]
        if not found:
            raise ValueError(f"{url}: no column {' or '.join(repr(s) for s in spellings)} (any case) in the header "
                             f"row; its columns are {[f.strip() for f in lines[0]]}")
        at[key] = found[0]
    entries, seen = [], set()
    for n, fields in enumerate(lines[1:], 2):
        try:
            name = fields[at["name"]].strip()
            width, height, resolution = (int(fields[at[k]].strip()) for k in ("width", "height", "resolution"))
        except (IndexError, ValueError):
            raise ValueError(f"{url} row {n}: {fields!r} does not give a file name and whole numbers for width, "
                             "height and resolution") from None
        if not name or name in seen or min(width, height, resolution) <= 0:
            raise ValueError(f"{url} row {n}: {fields!r} has an empty or repeated file name, or a width, height or "
                             "resolution that is not positive")
        seen.add(name)
        entries.append((name, width, height, resolution))
    if not entries:
        raise ValueError(f"{url}: a header row and no image rows")
    return entries


def _offered(entries: list[Entry]) -> str:
    """What the table offers params.resolution: each Resolution value with its images and their sizes."""
    groups: dict[int, dict[tuple[int, int], int]] = {}
    for _, width, height, resolution in entries:
        sizes = groups.setdefault(resolution, {})
        sizes[(width, height)] = sizes.get((width, height), 0) + 1
    lines = [f"{r} ({sum(sizes.values())} images, "
             + " and ".join(f"{n} of {w}x{h}" if len(sizes) > 1 else f"{w}x{h}" for (w, h), n in sorted(sizes.items()))
             + ")" for r, sizes in sorted(groups.items())]
    return ", ".join(lines[:SHOWN]) + (f" and {len(lines) - SHOWN} more" if len(lines) > SHOWN else "")


def _sorted_out(urls: list[str]) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    """(images by FileName, box tables by FileName, the other urls) of the expanded urls: a file is told by the
    extension of its name, an image `<FileName>.jpg`, a box table `<FileName>.txt`, in whatever folder."""
    images: dict[str, list[str]] = {}
    tables: dict[str, list[str]] = {}
    others: list[str] = []
    for url in urls:
        base = _file_name(url)
        stem, _, ext = base.rpartition(".")
        if base.startswith("._"):               # a macOS sidecar of a file, not a file of the set
            continue
        if stem and f".{ext.lower()}" in IMAGE_EXTS:
            images.setdefault(stem, []).append(url)
        elif stem and f".{ext.lower()}" == BOXES_EXT:
            tables.setdefault(stem, []).append(url)
        else:
            others.append(url)
    return images, tables, others


def _files(images: dict[str, list[str]], tables: dict[str, list[str]], chosen: list[Entry]) -> tuple[list[str],
                                                                                                    list[str]]:
    """(image url, box table url) of each chosen row. Every row must have exactly one of each among the urls, so
    that the planes of the images and of the tables are the same rows and a file that went missing is not passed
    over."""
    for what, found in ((f"image ({' or '.join(IMAGE_EXTS)})", images), (f"box table ({BOXES_EXT})", tables)):
        missing = [name for name, *_ in chosen if name not in found]
        if missing:
            raise ValueError(f"{len(missing)} of the {len(chosen)} table rows chosen have no {what} of their "
                             f"FileName among the files the urls stand for, e.g. {missing[:5]}; the urls give "
                             f"{len(found)} such files, e.g. {[u for us in list(found.values())[:3] for u in us]}")
        twice = [found[name] for name, *_ in chosen if len(found[name]) > 1]
        if twice:
            raise ValueError(f"{len(twice)} table rows have several {what} files of their FileName among the urls, "
                             f"e.g. {twice[0]}; the FileName must name one file")
    return [images[name][0] for name, *_ in chosen], [tables[name][0] for name, *_ in chosen]


def _table_bytes(io: IO, url: str) -> bytes:
    """The table of images, whole. It is opened first, which tells its length without reading it: a zip given whole
    in the place of the table is refused here and not downloaded."""
    try:
        with io.open(url) as fh:
            size = fh.seek(0, 2)
            if size > TABLE_MAX:
                raise ValueError(f"{url} is {size:,} bytes, too long for the CSV table of images (FileName, Width, "
                                 "Height, Resolution): it is the one url that does not stand for .jpg or .txt "
                                 "files. Give a zip's files as member globs, <zip>::<folder>/*.jpg and "
                                 "<zip>::<folder>/*.txt, and the table as a url of its own")
            fh.seek(0)
            return fh.read()
    except NeedsFetch:                          # a deflated zip member, or a host that does not serve ranges
        return io.fetch(url).read_bytes()


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _jpeg_header(data: bytes, url: str) -> tuple[int, int, int, int | None]:
    """(height, width, components, Exif orientation or None) from the segments before the scan; nothing is
    decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file (starts {data[:4]!r})")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit grey "
                                 "or 3-component JPEGs only")
            return ny, nx, ns, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for an empty file (an image without boxes)."""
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


def _check_classes(rows: list[Row], classes: list[str], url: str) -> None:
    used = sorted({cls for cls, *_ in rows})
    if used and used[-1] >= len(classes):
        counts = ", ".join(f"id {c}: {sum(1 for r in rows if r[0] == c)} boxes" for c in used[:SHOWN])
        raise ValueError(f"{url} uses class ids that params.classes ({classes}) does not name; it names ids "
                         f"0..{len(classes) - 1}, in id order, and the table has {counts}")


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], url: str) -> np.ndarray:
    """Boxes filled, largest first (by the area inside the image), so the smaller of two overlapping boxes is on
    top (file order breaks ties). A box covers every pixel it touches: its edges, in pixels, are moved outwards to
    pixel boundaries. instance: 1-based row number in the file; semantic: class id + 1. 0 is background. A box
    that reaches past the image is cut to it: the box of an object the border cuts. A box without width or height,
    or with nothing inside the image, raises: it is not a box of this image."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    _check_classes(rows, classes, url)
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) has no width or no height: "
                             f"{' '.join(str(v) for v in (cls, xc, yc, w, h))}")
        if not (x0 < nx and y0 < ny and x1 > 0 and y1 > 0):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} image altogether: pixels "
                             f"x {x0}..{x1}, y {y0}..{y1}; the fields of a box are fractions of the image")
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One table row per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx, uint8. Box tables: (Y, X),
    axes zyx, uint16."""

    access = "plane"        # a y/x region costs its file: one deflated member, a JPEG decoded whole or a table

    def __init__(self, io: IO, urls: list[str], size: tuple[int, int], pixel_nm: float | None, boxes: str | None,
                 classes: list[str] | None):
        self._io, self._urls, self._size = io, urls, size       # size: (height, width), from the table of images
        self._boxes, self._classes = boxes, classes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self._samples = 1
        if boxes is None:       # grey or colour is the first image's; every other image must agree
            self._samples = self._header(0, self._bytes(0))
        else:                   # a first file that is not a box table, or has classes not named, fails at open
            _check_classes(_rows(self._bytes(0), urls[0]), classes or [], urls[0])
        c = (3,) if self._samples == 3 else ()
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(urls),) + c + size
        self.dtype = np.dtype("uint8" if boxes is None else "uint16")
        # the table's Resolution counts pixels over a length the binding gives; a JPEG's own density is print size
        self.voxel_size_nm = None if pixel_nm is None else {"y": pixel_nm, "x": pixel_nm}

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._urls))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._urls))[z])[inner]    # IndexError when out of range, like numpy

    def _bytes(self, k: int) -> bytes:
        """File k whole: one zip member, staged (inflated and CRC-checked) by io in one request and cached."""
        return self._io.fetch(self._urls[k]).read_bytes()

    def _header(self, k: int, data: bytes) -> int:
        """The number of samples of image k (1 or 3), after checking its header against its table row."""
        url = self._urls[k]
        ny, nx, samples, orientation = _jpeg_header(data, url)
        if (ny, nx) != self._size:
            raise ValueError(f"{url}: a {nx}x{ny} image (width x height), but its row of the table of images says "
                             f"{self._size[1]}x{self._size[0]}; nothing is cut or padded")
        if orientation not in UNTURNED:
            raise ValueError(f"{url}: Exif orientation {orientation}, so its stored pixels are turned against the "
                             "picture a viewer shows and its boxes may be drawn on either; this snippet reads "
                             "images without an orientation only")
        return samples

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url, data = self._urls[k], self._bytes(k)
        if self._boxes is not None:
            a = _paint(self._size, _rows(data, url), self._boxes, self._classes or [], url)
        else:
            samples = self._header(k, data)         # refused before decoding when it is not what the array holds
            if samples != self._samples:
                kinds = {1: "grey", 3: "colour"}
                raise ValueError(f"{url}: a {kinds[samples]} JPEG, but the array's first image is "
                                 f"{kinds[self._samples]}; all images of one array must agree")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != self._size + ((3,) if samples == 3 else ()) or a.dtype != self.dtype:
                raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says {samples} samples of "
                                 f"{self._size}")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    resolution, length = p.get("resolution"), p.get("resolution_length_nm")
    boxes, classes = p.get("boxes"), p.get("classes")
    if resolution is not None and not (_whole(resolution) and resolution > 0):
        raise ValueError(f"params.resolution must be a whole number, a value of the table's Resolution column, got "
                         f"{resolution!r}")
    if length is not None and not (isinstance(length, (int, float)) and not isinstance(length, bool)
                                   and math.isfinite(length) and length > 0):
        raise ValueError("params.resolution_length_nm must be the length in nm over which Resolution counts pixels "
                         f"(100000 for pixels per 0.1 mm), got {length!r}")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if boxes is None and classes is not None:
        raise ValueError(f"params.classes applies to the box tables: set params.boxes ({' or '.join(BOX_MODES)}) to "
                         "read them, or drop it to read the images")
    if boxes is not None and classes is None:
        raise ValueError("params.boxes reads the box tables and needs params.classes: the class names in class id "
                         "order, the first is id 0")
    images, box_tables, others = _sorted_out([u for url in src.urls for u in io.expand(url)])
    if not images or not box_tables or len(others) != 1:
        raise ValueError("the urls must be the images and their box tables, as zip member globs "
                         "(<zip>::<folder>/*.jpg and <zip>::<folder>/*.txt), and one more url, the CSV table of "
                         f"images; {list(src.urls)} stand for {sum(map(len, images.values()))} image files "
                         f"({' or '.join(IMAGE_EXTS)}), {sum(map(len, box_tables.values()))} box tables "
                         f"({BOXES_EXT}) and {len(others)} other files{': ' if others else ''}"
                         f"{', '.join(others[:SHOWN])}")
    table = others[0]
    entries = _entries(_table_bytes(io, table), table)
    chosen = [e for e in entries if e[3] == resolution]
    if not chosen:
        raise ValueError(f"params.resolution is {resolution!r}; set it to one of the Resolution values of "
                         f"{table}, one array per value: {_offered(entries)}")
    sizes = sorted({(w, h) for _, w, h, _ in chosen})
    if len(sizes) != 1:
        raise ValueError(f"the {len(chosen)} rows of {table} with Resolution {resolution} are images of several "
                         f"sizes (width x height): {', '.join(f'{w}x{h}' for w, h in sizes[:SHOWN])}; this snippet "
                         "reads a Resolution whose images share one size")
    image_urls, table_urls = _files(images, box_tables, chosen)
    (width, height), pixel_nm = sizes[0], (None if length is None else length / resolution)
    return _Planes(io, image_urls if boxes is None else table_urls, (height, width), pixel_nm, boxes, classes)
