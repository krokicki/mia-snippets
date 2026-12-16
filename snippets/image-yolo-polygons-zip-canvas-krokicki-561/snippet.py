"""8-bit pictures of mixed format (TIFF, JPEG, PNG, BMP, told apart by their first bytes) and of differing height
and width, or the YOLO segmentation files that belong to them, from zip members or an HTTP directory chosen by
glob (or plain URLs), stacked along z, one picture per plane on a canvas.

A YOLO segmentation file is a text file with one polygon per line, `class x1 y1 x2 y2 ...`, the coordinates as
fractions of its picture's width and height. A file belongs to the picture with the same file name stem, in
whatever folder the two are (`images/val/a.png` and `labels/val/a.txt`, `imgs/a.tif` and
`groundtruth_labels/a.txt`).

What a set like this needs that the other YOLO polygon and picture readers refuse:

- the folder mixes formats under any extension, so a picture's format is what its first bytes say;
- a TIFF's first page is the picture, and further pages are read past when they are smaller copies of it (the
  thumbnail a camera program writes behind the picture); a second page of the picture's size is a stack and raises;
- the pictures differ in size. An array has one shape, so every plane is `params.canvas` (height, width): a
  picture's pixels unchanged at its top left, 0 beyond them, and its polygons on the same pixels. A picture's size
  is in its file only, so one that does not fit is found when its plane is read, and raises;
- the pictures differ in samples. The array is always zcyx with c = R, G, B: a grey picture gives its one sample
  three times, and an alpha sample is dropped where it is 255 throughout (anything else raises).

The urls of a label array are the picture urls of its raw, in the raw's order, plus the urls of the label files
(file names ending `.txt`): z follows the pictures, so plane k of the labels is the file of picture k of the raw.
`open_array` reads the listings only (and one file where a param is missing, to say what the files offer); `read`
gets the rest.
"""
from io import BytesIO

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

FILL = ("instance", "semantic")
LABEL_EXT = ".txt"      # a url whose file name ends so is a YOLO label file; every other url is a picture
SHOWN = 12              # how many file names an error lists
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
BMP = b"BM"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
FORMATS = "TIFF, JPEG, PNG or BMP"
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey with alpha", 6: "RGB with alpha"}    # IHDR colour types read here
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
SNAP = 1e-6         # YOLO text keeps 6 decimals of a fraction: a whole pixel reads back this close
EPS = 1e-9          # float round-off of an edge's crossing with a row, in pixels
CELLS = 1 << 22     # rows x edges worked on at once while filling one polygon

Header = tuple[str, int, int, int | None]   # format, height, width, Exif or TIFF orientation (None: not stated)
Polygon = tuple[int, np.ndarray]            # YOLO class id, (n, 2) fractions x, y


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _name(url: str) -> str:
    """A file's name without its folders."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and its last extension: what pairs a label file with its picture."""
    name = _name(url)
    return name.rpartition(".")[0] or name


def _exif_orientation(exif: bytes) -> int | None:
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


def _jpeg_header(data: bytes, url: str) -> Header:
    """From the segments before the scan of a JPEG; nothing is decoded."""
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
            orientation = _exif_orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit JPEGs "
                                 "of one component (grey) or three (colour) only")
            return "JPEG", ny, nx, orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _tiff_page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The first page, which must be the whole picture: 8-bit grey or RGB (with or without alpha), and every
    further series a smaller copy of it (a thumbnail), which is not read."""
    page, series = tif.pages[0], tif.series
    said = "; ".join(f"{s.axes} {tuple(s.shape)} {s.dtype}" for s in series[:SHOWN])
    samples = 1 if page.ndim == 2 else page.shape[page.axes.index("S")] if "S" in page.axes else 0
    if (page.axes not in ("YX", "YXS", "SYX") or page.dtype != np.uint8 or samples not in (1, 2, 3, 4)
            or page.photometric.name not in ("MINISBLACK", "RGB") or tuple(series[0].shape) != tuple(page.shape)):
        raise ValueError(f"{url}: a TIFF whose first page is {page.axes} {tuple(page.shape)} {page.dtype}, "
                         f"photometric {page.photometric.name}, in the series {said}; this snippet reads a picture "
                         "of one page, 8-bit grey (min-is-black) or RGB, with or without an alpha sample")
    ny, nx = page.imagelength, page.imagewidth
    for s in series[1:]:
        sy, sx = s.shape[s.axes.index("Y")], s.shape[s.axes.index("X")]
        if not (sy < ny and sx < nx):
            raise ValueError(f"{url}: a TIFF of {len(series)} series, {said}; this snippet reads the first page as "
                             "the picture and passes over further series only when each is smaller than it both "
                             "ways (a thumbnail). This file is a stack or a set of pictures, which another "
                             "snippet reads")
    return page


def _header(data: bytes, url: str) -> Header:
    """What a picture file states before its pixels: its format, by its first bytes, and its size. Nothing is
    decoded. Raises for a file that is none of the formats, or a kind of one that is not read here."""
    if data[:8] == PNG:
        if len(data) < 29 or data[12:16] != b"IHDR":
            raise ValueError(f"{url}: a PNG without an IHDR chunk at its start")
        if data[24] != 8 or data[25] not in PNG_KINDS:
            raise ValueError(f"{url}: a PNG of bit depth {data[24]} and colour type {data[25]}; this snippet reads "
                             f"8-bit PNGs of the colour types {PNG_KINDS} only (no palette, no 16 bit)")
        return "PNG", int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big"), None
    if data[:3] == JPEG:
        return _jpeg_header(data, url)
    if data[:4] in TIFF:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page = _tiff_page(tif, url)
            tag = page.tags.get("Orientation")
            return "TIFF", int(page.imagelength), int(page.imagewidth), None if tag is None else int(tag.value)
    if data[:2] == BMP and len(data) >= 34:
        size, bits, packed = (int.from_bytes(data[14:18], "little"), int.from_bytes(data[28:30], "little"),
                              int.from_bytes(data[30:34], "little"))
        nx, ny = (int.from_bytes(data[k:k + 4], "little", signed=True) for k in (18, 22))
        if size < 40 or bits != 24 or packed != 0 or nx < 1 or ny == 0:
            raise ValueError(f"{url}: a BMP with header size {size}, {nx} x {ny} (width x height), {bits} bits "
                             f"per pixel, compression {packed}; this snippet reads uncompressed 24-bit BMPs "
                             "(BITMAPINFOHEADER or later, BI_RGB) only")
        return "BMP", abs(ny), nx, None
    raise ValueError(f"{url}: not a {FORMATS} file (it starts {data[:8]!r}); every url whose file name does not "
                     f"end {LABEL_EXT} is taken as a picture")


def _bmp(data: bytes, ny: int, nx: int, url: str) -> np.ndarray:
    """An uncompressed 24-bit BMP, its header already checked, as (Y, X, 3): samples R, G, B, row 0 at the top.
    The file stores B, G, R in rows padded to 4 bytes, the bottom row first unless its height is negative."""
    offset, stride = int.from_bytes(data[10:14], "little"), (3 * nx + 3) // 4 * 4
    if offset + ny * stride > len(data):
        raise ValueError(f"{url}: BMP pixel data at byte {offset} ({ny} rows of {stride} bytes) does not fit "
                         f"its {len(data)} bytes")
    rows = np.frombuffer(data, np.uint8, ny * stride, offset).reshape(ny, stride)[:, :3 * nx].reshape(ny, nx, 3)
    bottom_up = int.from_bytes(data[22:26], "little", signed=True) > 0
    return rows[::-1, :, ::-1] if bottom_up else rows[:, :, ::-1]


def _samples(data: bytes, header: Header, url: str) -> np.ndarray:
    """The pixels of a picture as (Y, X, 1) for grey or (Y, X, 3) for R, G, B, uint8, as stored. An alpha sample
    is dropped, and must be 255 at every pixel."""
    kind, ny, nx, _ = header
    if kind == "PNG":
        a = np.asarray(imagecodecs.png_decode(data))
    elif kind == "JPEG":
        a = np.asarray(imagecodecs.jpeg_decode(data))
    elif kind == "BMP":
        a = _bmp(data, ny, nx, url)
    else:
        with tifffile.TiffFile(BytesIO(data)) as tif:
            page = _tiff_page(tif, url)
            a = page.asarray()
            if page.axes == "SYX":          # samples stored as separate planes
                a = np.moveaxis(a, 0, 2)
    if a.ndim == 2:
        a = a[:, :, None]
    if a.dtype != np.uint8 or a.shape[:2] != (ny, nx) or a.shape[2] not in (1, 2, 3, 4):
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its {kind} header says {ny} x {nx} (height x "
                         "width) of 8-bit samples")
    if a.shape[2] in (2, 4):
        alpha = a[:, :, -1]
        if int(alpha.min()) != 255:
            raise ValueError(f"{url}: its alpha sample ranges {int(alpha.min())}..{int(alpha.max())}; this snippet "
                             "drops an alpha sample only where it is 255 throughout, since the colours of a "
                             "picture that is not opaque are not the picture")
        a = a[:, :, :-1]
    return a


def _polygons(data: bytes, url: str) -> list[Polygon]:
    """The polygons of a YOLO segmentation file, one per non-blank line, in file order. A line of two points is
    the outline of a speck (the trace of a mask of one or two pixels) and is kept: `_mask` gives the pixels on the
    segment between them. A file whose every line has two points is a box table, and raises."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO label file") from None
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        tok = line.split()
        if not tok:
            continue
        try:
            cls, v = int(tok[0]), np.array(tok[1:], dtype=np.float64)
        except ValueError:
            raise ValueError(f"{url} line {n}: not `class x1 y1 x2 y2 ...` numbers: {line[:60]!r}") from None
        if cls < 0 or len(v) < 4 or len(v) % 2:
            raise ValueError(f"{url} line {n}: class {cls} with {len(v)} coordinates is not an outline of 2 or "
                             "more x y points")
        if not (np.isfinite(v).all() and v.min() >= 0 and v.max() <= 1):
            raise ValueError(f"{url} line {n}: coordinates outside 0..1 are not fractions of the picture's size")
        out.append((cls, v.reshape(-1, 2)))
    if out and all(len(v) == 2 for _, v in out):
        raise ValueError(f"{url}: every one of its {len(out)} lines has 4 values after the class, which is a YOLO "
                         "box table (x_center y_center width height), not outlines; this snippet fills "
                         "segmentation polygons only")
    if len(out) > 65535:
        raise ValueError(f"{url}: {len(out)} polygons exceed uint16 ids")
    return out


def _classes_of(polygons: list[Polygon]) -> dict[int, int]:
    """Class id -> number of polygons, for an error that says what a file offers."""
    ids = [cls for cls, _ in polygons]
    return {c: ids.count(c) for c in sorted(set(ids))}


def _pixels(v: np.ndarray, size: int) -> np.ndarray:
    """Fractions as pixel indices; one within the text's rounding of a whole pixel is that pixel."""
    p = v * size
    r = np.rint(p)
    return np.where(np.abs(p - r) <= SNAP * size, r, p)


def _mask(x: np.ndarray, y: np.ndarray, grid: tuple[int, int]) -> tuple[slice, slice, np.ndarray] | None:
    """The pixels (row j, column i) whose point (x = i, y = j) lies inside the polygon (even-odd rule) or on its
    outline, as the row and column slices of its bounding box and a boolean mask of that box; None when the
    polygon holds no pixel of the grid."""
    ny, nx = grid
    j0, j1 = max(0, int(np.ceil(y.min() - EPS))), min(ny - 1, int(np.floor(y.max() + EPS)))
    i0, i1 = max(0, int(np.ceil(x.min() - EPS))), min(nx - 1, int(np.floor(x.max() + EPS)))
    if j0 > j1 or i0 > i1:
        return None
    xb, yb = np.roll(x, -1), np.roll(y, -1)                     # edge k runs from (x, y)[k] to (xb, yb)[k]
    lo, hi = np.minimum(y, yb), np.maximum(y, yb)
    flat = lo == hi
    slope = (xb - x) / np.where(flat, 1.0, yb - y)
    diff = np.zeros((j1 - j0 + 1, i1 - i0 + 2), np.int32)       # +1 where a span starts, -1 after its last pixel

    def spans(rows: np.ndarray, left: np.ndarray, right: np.ndarray) -> None:
        a = np.maximum(np.ceil(left - EPS), i0).astype(np.int64) - i0
        b = np.minimum(np.floor(right + EPS), i1).astype(np.int64) - i0
        ok = a <= b
        np.add.at(diff, (rows[ok], a[ok]), 1)
        np.add.at(diff, (rows[ok], b[ok] + 1), -1)

    step = max(1, CELLS // len(x))
    for start in range(j0, j1 + 1, step):
        rows = np.arange(start, min(start + step, j1 + 1), dtype=np.float64)[:, None]
        cross = x + (rows - y) * slope                          # where each edge's line meets each row
        # the polygon just below each row line, then just above it: together with the edges lying on the
        # row, their closed spans are the row's points inside the polygon or on its outline
        for meets in ((lo <= rows) & (rows < hi), (lo < rows) & (rows <= hi)):
            xs = np.sort(np.where(meets, cross, np.inf), axis=1)
            left, right = xs[:, 0:xs.shape[1] // 2 * 2:2], xs[:, 1::2]      # crossings pair up along a row
            r, k = np.nonzero(np.isfinite(right))
            spans(r + start - j0, left[r, k], right[r, k])
        r, k = np.nonzero(flat & (rows == y))
        spans(r + start - j0, np.minimum(x, xb)[k], np.maximum(x, xb)[k])
    return slice(j0, j1 + 1), slice(i0, i1 + 1), np.cumsum(diff, axis=1)[:, :-1] > 0


def _paint(polygons: list[Polygon], canvas: tuple[int, int], size: tuple[int, int], fill: str,
           n_classes: int | None, url: str) -> np.ndarray:
    """A plane of `canvas` with the polygons of one file filled on the picture of `size` (height, width) at its
    top left, largest first, so the smaller of two overlapping polygons is on top (file order breaks ties).
    instance: the polygon's 1-based number in the file; semantic: its class id + 1. 0 is background."""
    out = np.zeros(canvas, np.uint16)
    shapes = []
    for cls, v in polygons:
        if n_classes is not None and cls >= n_classes:
            raise ValueError(f"{url}: a polygon of class id {cls}, but params.classes names the ids "
                             f"0..{n_classes - 1} only; the file has the class ids {_classes_of(polygons)} "
                             "(id: polygons)")
        x, y = _pixels(v[:, 0], size[1]), _pixels(v[:, 1], size[0])
        area = abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2
        shapes.append((area, x, y, cls))
    for i in sorted(range(len(shapes)), key=lambda i: -shapes[i][0]):
        _, x, y, cls = shapes[i]
        hit = _mask(x, y, size)
        if hit is not None:
            rows, cols, mask = hit
            out[rows, cols][mask] = i + 1 if fill == "instance" else cls + 1
    return out


def _fits(header: Header, canvas: tuple[int, int], url: str) -> None:
    if header[1] > canvas[0] or header[2] > canvas[1]:
        raise ValueError(f"{url}: the picture is {header[1]} x {header[2]} (height x width) and does not fit "
                         f"params.canvas {list(canvas)}; the canvas must be at least the largest height and the "
                         "largest width among the array's pictures (give the raw and its labels the same)")


class _Planes:
    """One picture per z plane, each on a canvas. Pictures: axes zcyx (c = R, G, B), uint8. Label files: axes
    zyx, uint16; `labels[k]` is the file of picture k."""

    def __init__(self, io: IO, images: list[str], canvas: tuple[int, int], labels: list[str] | None,
                 fill: str | None, n_classes: int | None):
        self._io, self._images, self._canvas = io, images, canvas
        self._labels, self._fill, self._n_classes = labels, fill, n_classes
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: a crop reads it more than once
        self.axes = "zcyx" if labels is None else "zyx"
        self.shape = (len(images),) + ((3,) if labels is None else ()) + canvas
        self.dtype = np.dtype("uint8" if labels is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # a picture's density is a print size, and a label file has none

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
            self._last = (k, self._picture(k) if self._labels is None else self._polygons(k))
        return self._last[1]

    def _picture(self, k: int) -> np.ndarray:
        url = self._images[k]
        data = _bytes(self._io, url)
        header = _header(data, url)
        _fits(header, self._canvas, url)        # refused before anything is decoded
        a = _samples(data, header, url)
        out = np.zeros(self.shape[1:], self.dtype)
        out[:, :header[1], :header[2]] = np.moveaxis(a, 2, 0)   # a grey picture's one sample fills R, G and B
        return out

    def _polygons(self, k: int) -> np.ndarray:
        url = self._labels[k]
        polygons = _polygons(_bytes(self._io, url), url)
        if not polygons:        # nothing to draw: the picture, whose size only the polygons need, is not read
            return np.zeros(self._canvas, self.dtype)
        image = self._images[k]
        header = _, ny, nx, orientation = _header(_bytes(self._io, image), image)
        _fits(header, self._canvas, image)
        if orientation is not None and 2 <= orientation <= 8:
            raise ValueError(f"{url}: {image} states the orientation {orientation}, so its stored pixels are "
                             "turned against the picture a viewer shows, and a label file does not say which of "
                             "the two its fractions are of; this snippet does not read polygons of turned pictures")
        return _paint(polygons, self._canvas, (ny, nx), self._fill, self._n_classes, url)


def _expand(urls: tuple[str, ...], io: IO) -> tuple[list[str], list[str]]:
    """(picture urls, label file urls). Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching
    files, sorted by name; the urls stay in binding order."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    images = [u for u in out if not _name(u).lower().endswith(LABEL_EXT)]
    if not images:
        raise ValueError("the urls name no picture: a label array's urls are the picture urls of its raw, in the "
                         f"raw's order, and the urls of the {LABEL_EXT} label files")
    return images, [u for u in out if _name(u).lower().endswith(LABEL_EXT)]


def _pair(images: list[str], labels: list[str]) -> list[str]:
    """The label file of each picture, in the pictures' order, found by file name stem. Every picture must have
    a file and every file a picture, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in labels:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two label files with one file name stem, so "
                             "neither can be paired with a picture by it; bind the folders (train, val) as "
                             "separate arrays")
    stems = [_stem(url) for url in images]
    if len(set(stems)) != len(stems):
        twice = sorted({s for s in stems if stems.count(s) > 1})[:SHOWN]
        raise ValueError("several pictures have the same file name stem, so a label file cannot be paired by it "
                         f"(bind the folders as separate arrays): {twice}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(labels)} label files have no picture of the same file name "
                         f"stem among the {len(images)} picture urls, e.g. "
                         f"{[_name(by_stem[s]) for s in extra[:SHOWN]]}")
    if missing := [u for u, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(images)} pictures have no {LABEL_EXT} label file of the "
                         f"same file name stem among the {len(labels)} label files, e.g. "
                         f"{[_name(u) for u in missing[:SHOWN]]}; bind the pictures that have one")
    return [by_stem[s] for s in stems]


def _canvas(value: object) -> tuple[int, int] | None:
    if (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)):
        return value[0], value[1]
    return None


def open_array(src: Source, io: IO) -> Array:
    fill, classes = src.params.get("fill"), src.params.get("classes")
    if fill is not None and fill not in FILL:
        raise ValueError(f"params.fill must be one of {FILL}, got {fill!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    images, labels = _expand(src.urls, io)
    canvas = _canvas(src.params.get("canvas"))
    wrong = (f"params.canvas must be [height, width] in pixels, got {src.params.get('canvas')!r}: the shape of "
             "every plane, at least the largest height and the largest width among the array's pictures, each of "
             "which lies at the top left of its plane with 0 beyond it. ")
    if not labels:
        if fill is not None or classes is not None:
            raise ValueError(f"the urls name no {LABEL_EXT} label file: params.fill and params.classes belong to "
                             "a label array, whose urls are its raw's picture urls and the label files' urls")
        if canvas is None:
            kind, ny, nx, _ = _header(_bytes(io, images[0]), images[0])
            raise ValueError(f"{wrong}The first of the {len(images)} pictures, {images[0]}, is a {kind} of {ny} x "
                             f"{nx} (height x width); the sizes of the others are in their files, read when "
                             "their planes are, and a picture that does not fit raises there with its size")
        return _Planes(io, images, canvas, None, None, None)
    paired = _pair(images, labels)
    if fill is None or (fill == "semantic") != (classes is not None):
        found = _classes_of(_polygons(_bytes(io, paired[0]), paired[0]))
        raise ValueError("a label array needs params.fill: 'instance' (each polygon filled with its 1-based "
                         "number among the lines of its file; no params.classes) or 'semantic' (with its class "
                         "id + 1, and params.classes the class names in class id order from 0). Got fill "
                         f"{fill!r} and classes {classes!r}. The first of the {len(paired)} label files, "
                         f"{paired[0]}, has the class ids {found} (id: polygons); what the ids mean is in the "
                         "dataset's description, not in the files")
    if canvas is None:
        raise ValueError(wrong + "Give a label array the canvas of the raw it pairs with")
    return _Planes(io, images, canvas, paired, fill, None if classes is None else len(classes))
