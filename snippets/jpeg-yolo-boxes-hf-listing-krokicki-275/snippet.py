"""8-bit JPEG or PNG images of a Hugging Face dataset repository, or the YOLO box tables that belong to them,
named by the repository's repo-info JSON and chosen by pattern, stacked along z, one image per plane.

For a repository of single files: `resolve/<revision>/<folder>/` has no directory index, so no glob url can be
expanded, and thousands of plain urls are not a binding. The one url of an array is the repo-info document
`https://huggingface.co/api/datasets/<owner>/<repo>`, whose `siblings` name every file of the repository and
whose `sha` is the commit they are listed at. `params.images` (and `params.tables` for a label array) are
`fnmatch` patterns over those names; each chosen file is read at `.../resolve/<sha>/<name>`.

What is read is what jpeg-yolo-boxes-2 reads, the same way. An image keeps its samples: an RGB file is three
`c` planes (the alpha channel of a PNG is left out when it is 255 everywhere, and raises otherwise); a file is
what its first bytes say it is. A YOLO box table is a text file with one row per box, `class x_center y_center
width height`, the four numbers as fractions of the image width and height. It belongs to the image with the
same file name stem, wherever the two files are, and becomes a label plane on that image's grid, read from the
image's header, with every box filled: by its 1-based row number (`boxes: instance`) or by its class id + 1
(`boxes: semantic`). The images are returned as stored. When an image has an Exif orientation of 2..8,
`drawn_on` says whether its boxes are fractions of the picture as displayed (they are turned back onto the
stored pixels) or of the stored pixels.

A label array has the `images` pattern of its raw, so its planes follow the raw's order: plane k is the table
of image k. `open_array` reads the listing and the first image's header (and the first table); `read` gets the
rest.
"""
import fnmatch
import json
import math
import re
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

# a Hugging Face dataset's repo-info url: <origin>/api/datasets/<owner>/<repo>[/revision/<revision>][?<query>]
LISTING = re.compile(r"(https?://[^/?#]+)/api/datasets/([^/?#]+/[^/?#]+?)(?:/revision/[^?#]+?)?/?(?:\?[^#]*)?")
COMMIT = re.compile(r"[0-9a-f]{40}")
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
OFFERED = 24            # how many groups of files an error names
BOX_MODES = ("instance", "semantic")
FRAMES = ("displayed", "stored")
# Exif orientation -> (swap, flip x, flip y): how a point (u, v) of the displayed picture, as fractions of its
# width and height, lies in the stored image: x = v if swap else u, y = u if swap else v, then 1 - x / 1 - y
TURNS = {1: (False, False, False), 2: (False, True, False), 3: (False, True, True), 4: (False, False, True),
         5: (True, False, False), 6: (True, False, True), 7: (True, True, True), 8: (True, True, False)}
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_SAMPLES = {0: 1, 2: 3, 4: 1, 6: 3}     # PNG colour type -> samples kept: grey, RGB, grey + alpha, RGB + alpha
UNTAGGED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)


def _bytes(io: IO, url: str, size: int | None) -> bytes:
    """The whole file. `size` is what the listing says it holds, where it says: another length is refused."""
    try:
        with io.open(url) as f:
            data = f.read()
    except NeedsFetch:          # a server without Range: stage the whole file
        data = io.fetch(url).read_bytes()
    if size is not None and len(data) != size:
        raise ValueError(f"{url}: {len(data)} bytes, the listing says {size}")
    return data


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


def _header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) of a JPEG or PNG, whichever the first bytes say the file
    is, whatever its name; nothing is decoded."""
    if data[:8] == PNG_MAGIC:
        return _png_header(data, url)
    if data[:3] == b"\xff\xd8\xff":
        return _jpeg_header(data, url)
    raise ValueError(f"{url}: neither a JPEG nor a PNG file: header={data[:4]!r}")


def _png_header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """Shape from IHDR, without the alpha channel, and the orientation of an eXIf chunk before the pixel data."""
    if data[12:16] != b"IHDR" or len(data) < 33:
        raise ValueError(f"{url}: a PNG without an IHDR chunk first")
    nx, ny, bits, colour = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
    if bits != 8 or colour not in PNG_SAMPLES:
        raise ValueError(f"{url}: a {bits}-bit PNG of colour type {colour}; this snippet reads 8-bit grey or RGB "
                         "PNGs (with or without alpha) only, no palette and no 16-bit")
    pos, orientation = 33, None
    while pos + 8 <= len(data) and data[pos + 4:pos + 8] not in (b"IDAT", b"IEND"):
        length = int.from_bytes(data[pos:pos + 4], "big")
        if data[pos + 4:pos + 8] == b"eXIf":
            orientation = _orientation(data[pos + 8:pos + 8 + length])
        pos += 12 + length
    return ((ny, nx) if PNG_SAMPLES[colour] == 1 else (ny, nx, 3)), orientation


def _decode(data: bytes, url: str) -> np.ndarray:
    """The samples of a JPEG or PNG as (Y, X) or (Y, X, 3). A PNG's alpha channel is left out when it is 255
    everywhere; any other alpha raises, since the picture would then not be its colour samples alone."""
    if data[:8] != PNG_MAGIC:
        return np.asarray(imagecodecs.jpeg_decode(data))
    a = np.asarray(imagecodecs.png_decode(data))
    if a.ndim == 3 and a.shape[2] in (2, 4):
        if a[..., -1].min() != 255:
            raise ValueError(f"{url}: a PNG whose alpha channel is not 255 everywhere; this snippet reads opaque "
                             "images only")
        a = a[..., 0] if a.shape[2] == 2 else a[..., :3]
    return a


def _jpeg_header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) from the segments before the scan; nothing is decoded."""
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
            return ((ny, nx) if ns == 1 else (ny, nx, ns)), orientation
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


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], turn: tuple[bool, bool, bool],
           overhang: int, url: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (file order breaks ties).
    A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries. instance:
    1-based row number in the file; semantic: class id + 1. 0 is background. `turn` (TURNS) takes the boxes from
    the displayed picture to the stored image, whose shape `shape` is. A box may reach up to `overhang` pixels
    past the image and is clipped to it; further out, or with nothing left inside, it raises."""
    swap, flip_x, flip_y = turn
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        if cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class id {cls}, but params.classes names ids "
                             f"0..{len(classes) - 1} only")
        if swap:
            xc, yc, w, h = yc, xc, h, w
        xc, yc = 1 - xc if flip_x else xc, 1 - yc if flip_y else yc
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1) or over > overhang:
            raise ValueError(f"{url}: box {i + 1} (class {cls}) is empty or reaches outside the {nx}x{ny} image: "
                             f"stored pixels x {x0}..{x1}, y {y0}..{y1}"
                             + (f"; that is {over} px past the edge and params.overhang allows {overhang}"
                                if over > 0 else ""))
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} image altogether")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx. Box tables: (Y, X), axes zyx."""

    def __init__(self, io: IO, sizes: dict[str, int | None], images: list[str], tables: list[str] | None,
                 boxes: str | None, classes: list[str] | None, drawn_on: str | None, overhang: int):
        self._io, self._sizes, self._images, self._tables = io, sizes, images, tables     # sizes: by file url
        self._boxes, self._classes = boxes, classes
        self._drawn_on, self._overhang = drawn_on, overhang
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded file: its c planes are read in turn
        self._file_shape = _header(self._get(images[0]), images[0])[0]    # every image must have this shape
        if tables is not None:
            _rows(self._get(tables[0]), tables[0])       # a first file that is not a box table fails at open
        c = () if tables is not None else self._file_shape[2:]     # () or (3,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(images),) + c + self._file_shape[:2]
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file, which is decoded whole
        self.voxel_size_nm = None       # JPEG and PNG densities describe print size, and a box table has none

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._file(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._file(range(len(self._images))[z])[inner]   # IndexError when out of range, like numpy

    def _get(self, url: str) -> bytes:
        return _bytes(self._io, url, self._sizes[url])

    def _file(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X), its image checked against the array's shape."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image = self._images[k]
        data = self._get(image)
        shape, orientation = _header(data, image)           # refused before decoding when it is another shape
        if shape != self._file_shape:
            raise ValueError(f"{image}: {shape}, not the first image's {self._file_shape}; all images of one "
                             "array must agree")
        if self._tables is None:
            a = _decode(data, image)
            if a.shape != shape or a.dtype != self.dtype:
                raise ValueError(f"{image}: decoded as {a.dtype} {a.shape}, its header says {shape}")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            table = self._tables[k]
            rows = _rows(self._get(table), table)
            turned = orientation not in UNTAGGED
            if rows and turned and self._drawn_on is None:
                raise ValueError(f"{table}: {image} has Exif orientation {orientation}, so its stored pixels are "
                                 "turned against the picture a viewer shows; set params.drawn_on to say which of "
                                 f"the two the box fractions are of ({' or '.join(FRAMES)})")
            if rows and turned and self._drawn_on == "displayed" and orientation not in TURNS:
                raise ValueError(f"{image}: Exif orientation {orientation} is not one of 0..8")
            turn = TURNS[orientation if turned and self._drawn_on == "displayed" else 1]
            a = _paint(shape[:2], rows, self._boxes, self._classes, turn, self._overhang, table)
        self._last = (k, a)
        return a


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs a box table with its image."""
    name = url.rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _pair(images: list[str], tables: list[str]) -> list[str]:
    """The box table of each image, in the images' order, found by file name stem. Every image must have exactly
    one table and every table an image, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in tables:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two box tables with one stem")
    stems = [_stem(url) for url in images]
    if len(set(stems)) != len(stems):
        twice = sorted(s for s, n in Counter(stems).items() if n > 1)[:5]
        raise ValueError(f"several images have the same file name stem, so a box table cannot be paired by it: "
                         f"{twice}")
    if missing := [u for u, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} image(s) have no box table of the same stem among the files "
                         f"params.tables matches, e.g. {missing[:3]}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} box table(s) have no image of the same stem among the files "
                         f"params.images matches, e.g. {[by_stem[s] for s in extra[:3]]}")
    return [by_stem[s] for s in stems]


def _quote(name: str) -> str:
    """`name` as a url path: every byte but letters, digits and `-._~/` percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in name.encode("utf-8"))


def _listing(io: IO, url: str) -> tuple[str, dict[str, int | None]]:
    """(the url that the repository's file names are appended to, at the commit the document lists;
    {file name in the repository: its size in bytes, or None where the document gives none})."""
    m = LISTING.fullmatch(url)
    if m is None:
        raise ValueError("the url must be the repo-info document of a Hugging Face dataset, "
                         "https://huggingface.co/api/datasets/<owner>/<repo> (optionally /revision/<revision> "
                         f"and ?blobs=true, which adds the file sizes), got {url!r}")
    try:
        doc = json.loads(io.fetch(url).read_text(encoding="utf-8"))
        commit, siblings = doc["sha"], [(s["rfilename"], s.get("size")) for s in doc["siblings"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f"{url}: not a Hugging Face repo-info document (a JSON object with `sha`, the commit, "
                         "and `siblings`, one `{rfilename: <path in the repository>}` per file)") from None
    if not (isinstance(commit, str) and COMMIT.fullmatch(commit)):
        raise ValueError(f"{url}: `sha` is {str(commit)[:80]!r}, not a commit id of 40 hex digits")
    if not all(isinstance(name, str) for name, _ in siblings):
        raise ValueError(f"{url}: a `siblings` entry has an `rfilename` that is not a string")
    if len({name for name, _ in siblings}) != len(siblings):
        raise ValueError(f"{url}: `siblings` names a file twice")
    sizes = {name: size if isinstance(size, int) and not isinstance(size, bool) else None
             for name, size in siblings}
    return f"{m[1]}/datasets/{m[2]}/resolve/{commit}/", sizes


def _offered(names: list[str]) -> str:
    """What a listing holds, as the patterns that would choose it: `<folder>/*.<extension>` and how many files
    (a file without an extension under its own name)."""
    groups: Counter[str] = Counter()
    for name in sorted(names):
        last = name.rpartition("/")[2]
        groups[name if "." not in last[1:] else name[:len(name) - len(last)] + "*." + last.rpartition(".")[2]] += 1
    shown = [f"{pattern} ({n})" for pattern, n in list(groups.items())[:OFFERED]]
    return ", ".join(shown) + (f", and {len(groups) - OFFERED} more groups" if len(groups) > OFFERED else "")


def _select(names: list[str], pattern: object, key: str, listing: str) -> list[str]:
    """The names `pattern` matches (fnmatch; `*` crosses `/`), sorted. A pattern that is missing or matches
    nothing raises with what the listing holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{key} must be a pattern over the file names of the repository, e.g. "
                         f"'train/images/*.jpg', got {pattern!r}; {listing} lists {len(names)} files: "
                         f"{_offered(names)}")
    chosen = sorted(name for name in names if fnmatch.fnmatchcase(name, pattern))
    if not chosen:
        raise ValueError(f"params.{key} {pattern!r} matches none of the {len(names)} files {listing} lists: "
                         f"{_offered(names)}")
    for name in chosen:
        parts = name.split("/")
        if "\\" in name or any(p in ("", ".", "..") for p in parts) or any(ord(ch) < 32 for ch in name):
            raise ValueError(f"{listing}: the file name {name[:200]!r} is not a path below the repository's root")
    return chosen


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, count = src.params.get("boxes"), src.params.get("classes"), src.params.get("count")
    drawn_on, overhang = src.params.get("drawn_on"), src.params.get("overhang")
    if drawn_on is not None and drawn_on not in FRAMES:
        raise ValueError(f"params.drawn_on must be one of {FRAMES}, got {drawn_on!r}")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if overhang is not None and (isinstance(overhang, bool) or not isinstance(overhang, int) or overhang < 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    if len(src.urls) != 1:
        raise ValueError("jpeg-yolo-boxes-hf-listing-krokicki-275 takes one url, the repo-info document of a "
                         "Hugging Face dataset (https://huggingface.co/api/datasets/<owner>/<repo>); the files "
                         f"are chosen with params.images and params.tables, got {list(src.urls)}")
    listing = src.urls[0]
    base, sizes = _listing(io, listing)
    names = list(sizes)
    images = _select(names, src.params.get("images"), "images", listing)
    if count is not None and (isinstance(count, bool) or count != len(images)):
        raise ValueError(f"params.count is {count!r}, but params.images {src.params['images']!r} matches "
                         f"{len(images)} files of {listing}")
    by_url = {base + _quote(name): size for name, size in sizes.items()}      # file url -> listed size
    image_urls = [base + _quote(name) for name in images]
    if src.params.get("tables") is None:
        if boxes is not None or classes is not None or drawn_on is not None or overhang is not None:
            raise ValueError("params.boxes, params.classes, params.drawn_on and params.overhang apply to a label "
                             "array, which has params.tables (the pattern of the box tables) beside its raw's "
                             "params.images")
        return _Planes(io, by_url, image_urls, None, None, None, None, 0)
    tables = _select(names, src.params["tables"], "tables", listing)
    if both := sorted(set(images) & set(tables)):
        raise ValueError(f"params.images and params.tables both match {len(both)} file(s), e.g. {both[:3]}")
    if boxes is None or classes is None:
        raise ValueError(f"params.tables names box tables: set params.boxes ({' or '.join(BOX_MODES)}) and "
                         "params.classes (the class names, in class id order from 0)")
    paired = _pair(image_urls, [base + _quote(name) for name in tables])
    return _Planes(io, by_url, image_urls, paired, boxes, classes, drawn_on, overhang or 0)
