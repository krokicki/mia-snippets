"""Colour photographs of differing height and width, members of one zip (JPEG files, and PNG files whatever
their names end in), and the MS COCO JSON that lists every image with its size and its `bbox` annotations (a
member of the zip or a file of its own): the images of one size as one array, one image per z plane, or their
boxes painted on the same planes.

An array has one shape and holds the images of one size, `params.size` ([height, width]), as the COCO file's
`images[]` state it: no plane is padded, cropped or resampled, and a set of several sizes is bound as one array
per size. The sizes come from the COCO file, so `open_array` reads the zip's directory and the JSON and no image;
`read` fetches the file of each plane it is asked for, one zip member at a time, and decodes it as what its
first bytes say it is: a JPEG, or an 8-bit RGB PNG (a set converted in part keeps PNGs under `.jpg` names).

A plane is its picture as shown, not as stored. A camera that is held turned stores its pixels as the sensor
gives them and writes the turn into the Exif Orientation tag; a browser, and the annotation tool that runs in
one, shows the picture turned, and a COCO file written from there states the turned height and width and places
its boxes in that frame. So `read` applies a JPEG's Exif Orientation (2 ... 8: mirrored, turned by a half or a
quarter turn, transposed) to the decoded pixels, and then requires the height and width of the picture as shown
to be those of its `images[]` entry. A file without the tag (or with 1) is read as stored. A file whose size
still differs raises, and so does one that is stored as the transpose of its entry and states no turn: which
way it was turned is then not known, and is not guessed. A PNG is read as stored; one whose `eXIf` chunk
states a turn raises, since programs differ in whether they show a PNG turned.

The urls are the zip and then the COCO file. `params.images` is a pattern over the zip's member names; a member
is the `images[]` entry whose `file_name` has its base name. The planes are the matched members of the array's
size in the natural order of their base names. Without `params.boxes` the array is the images (R, G, B as c);
with it the array is the boxes, each `[x, y, width, height]` filled with its number among its image's annotations
(`instance`) or with its class (`semantic`): its `category_id`, or with `params.classes` the 1-based position of
its category's name in that list, which is how a file whose category ids start at 0 keeps its first class out of
the background. No `segmentation` is needed or read.
"""
import json
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 30          # folders, names, sizes or boxes listed in an error before it is cut
ID_MAX = 65535      # the boxes are uint16
ORIENTATION = 0x0112    # the Exif tag: where row 0 and column 0 of the stored pixels lie in the picture as shown
SHOWS = {2: "mirrored left to right", 3: "turned by half a turn", 4: "mirrored top to bottom",
         5: "transposed (rows and columns exchanged)", 6: "turned a quarter turn clockwise",
         7: "transposed and turned by half a turn", 8: "turned a quarter turn anticlockwise"}
PNG = b"\x89PNG\r\n\x1a\n"
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Image(NamedTuple):
    """One plane: a zip member and what the COCO file says of it."""
    url: str                    # <zip url>::<member>
    base: str                   # the member's name without its folder: the images[].file_name it is
    id: int                     # images[].id
    size: tuple[int, int]       # images[].height, images[].width


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _members(url: str, io: IO) -> list[str]:
    """The zip's member names: its directory by range, or from the zip staged whole where the server gives no
    range."""
    try:
        return io.list(url)
    except NeedsFetch:
        io.fetch(url)
        return io.list(url)


def _file(url: str, io: IO) -> Path:
    """The whole file or zip member at `url`, staged. A member is one request for its own bytes; where the
    server gives no range, its zip is staged whole once and the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        container, member = _split(url)
        if member is None:
            raise
        io.fetch(container)
        return io.fetch(url)


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _natural(name: str) -> tuple[list[tuple[int, int | str]], str]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t], name


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pick(names: list[str], pattern: object, url: str) -> dict[str, str]:
    """The members `pattern` matches, by base name. A missing pattern, one that matches nothing and two matches
    of one base name raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the images, "
                         f"e.g. 'folder/*.jpg'. {url} holds: {_offers(names)}")
    by_base: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _base(name) in by_base:
            raise ValueError(f"params.images {pattern!r} matches two files named {_base(name)!r} "
                             f"({by_base[_base(name)]}, {name}); the COCO file names an image by its file name, "
                             f"so one array holds one folder. {url} holds: {_offers(names)}")
        by_base[_base(name)] = name
    if not by_base:
        raise ValueError(f"params.images {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return by_base


def _document(url: str, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url or a zip member), parsed."""
    try:
        doc = json.loads(_file(url, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the second url is the COCO JSON of the "
                         "images") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{url}: not a COCO JSON (an object with an `images` list); the second url is the COCO "
                         "JSON of the images")
    return doc


def _images(doc: dict, members: dict[str, str], zip_url: str, where: str) -> list[_Image]:
    """The matched members in the natural order of their base names, each with the id, height and width of the
    images[] entry whose file_name has its base name."""
    listed: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if isinstance(entry, dict) and isinstance(entry.get("file_name"), str):
            listed.setdefault(_base(entry["file_name"].replace("\\", "/")), []).append(entry)
    lone = sorted((b for b in members if b not in listed), key=_natural)
    if lone:
        raise ValueError(f"{where} lists {len(listed)} file names in images[] (e.g. "
                         f"{_cut(sorted(listed, key=_natural)[:3])}), and {len(lone)} of the {len(members)} "
                         f"members of {zip_url} that params.images matches are not among them: {_cut(lone)}. "
                         "Every plane takes its size and its boxes from the COCO file, so narrow params.images "
                         "to the images this file lists")
    out: list[_Image] = []
    by_id: dict[int, str] = {}
    for base in sorted(members, key=_natural):
        if len(listed[base]) != 1:
            raise ValueError(f"{where}: {len(listed[base])} images[] entries have the file name {base!r}; "
                             "the image's size and boxes are then not one")
        entry = listed[base][0]
        if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width"))):
            raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number id, height and width: "
                             f"{str(entry)[:200]}")
        if entry["id"] in by_id:
            raise ValueError(f"{where}: images[] gives the id {entry['id']} to {by_id[entry['id']]!r} and to "
                             f"{base!r}; an annotation names its image by id")
        by_id[entry["id"]] = base
        out.append(_Image(f"{zip_url}::{members[base]}", base, entry["id"], (entry["height"], entry["width"])))
    return out


def _of_size(images: list[_Image], size: object, where: str) -> list[_Image]:
    """The images of the array: those of `size` ([height, width]), or all of them when they have one size and
    none is given. Any other case raises with the sizes the COCO file states and the number of images of each."""
    count = Counter(image.size for image in images)
    offer = (f"{where} states these [height, width] for the {len(images)} images that params.images matches "
             "(with the number of images): "
             + _cut([f"[{ny}, {nx}] ({n})" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]))
    if size is None:
        if len(count) > 1:
            raise ValueError("the images of one array have one height and width, and these differ: give "
                             f"params.size, and bind one array per size. {offer}")
        return images
    if not (isinstance(size, list) and len(size) == 2 and all(_whole(v) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, got {size!r}. {offer}")
    if tuple(size) not in count:
        raise ValueError(f"params.size {size} is the size of no image. {offer}")
    return [image for image in images if image.size == tuple(size)]


def _categories(doc: dict, where: str) -> dict[int, str]:
    """categories[] as id -> name."""
    if not isinstance(doc.get("categories"), list):
        raise ValueError(f"{where}: no `categories` list; params.boxes 'semantic' fills a box with its class, "
                         "which must be a category of categories[]")
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id")) and isinstance(c.get("name"), str)):
            raise ValueError(f"{where}: a categories[] entry without a whole-number id and a name: {str(c)[:200]}")
        if c["id"] in out:
            raise ValueError(f"{where}: categories[] gives the id {c['id']} to {out[c['id']]!r} and to "
                             f"{c['name']!r}")
        out[c["id"]] = c["name"]
    return out


def _values(doc: dict, classes: object, where: str) -> tuple[dict[int, int], str]:
    """category_id -> the value its boxes are filled with, and the file's categories as an error shows them.

    Without `classes` a category's value is its id, for the ids in 1..65535. With it, a category's value is the
    1-based position of its name in the list; every name must be the name of one category of the file."""
    known = _categories(doc, where)
    offer = (f"{where} has the categories (id: name) "
             + _cut([f"{i}: {name!r}" for i, name in sorted(known.items())])
             + "; as params.classes in the order of their ids: "
             + json.dumps([name for _, name in sorted(known.items())][:SHOWN], ensure_ascii=False))
    if classes is None:
        return {i: i for i in known if 1 <= i <= ID_MAX}, offer
    if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
            and len(set(classes)) == len(classes) and len(classes) <= ID_MAX):
        raise ValueError("params.classes must be a list of different category names (a box is filled with the "
                         f"1-based position of its category's name in it), got {str(classes)[:200]}. {offer}")
    ids: dict[str, list[int]] = {}
    for i, name in known.items():
        ids.setdefault(name, []).append(i)
    wrong = [c for c in classes if len(ids.get(c, [])) != 1]
    if wrong:
        raise ValueError(f"params.classes names {wrong}, each of which must be the name of exactly one category. "
                         f"{offer}")
    return {ids[c][0]: k + 1 for k, c in enumerate(classes)}, offer


def _boxes(doc: dict, images: list[_Image], mode: str, classes: object, outside: object,
           where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in painting order: largest first, by the
    area width * height that `bbox` gives, annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), i.e. each edge moved to the nearest pixel edge. The part beyond the image is cut. The
    boxes that then keep no pixel raise together, or are left out with `outside` 'drop'."""
    if outside not in (None, "drop"):
        raise ValueError("params.outside must be 'drop' (boxes that cover no pixel of their image are left out) "
                         f"or left out (such a box raises), got {outside!r}")
    if not isinstance(doc.get("annotations"), list):
        raise ValueError(f"{where}: no `annotations` list, so there are no boxes to paint")
    value_of, offer = _values(doc, classes, where) if mode == "semantic" else ({}, "")
    plane_of = {image.id: k for k, image in enumerate(images)}
    rows: list[list[tuple[float, int, int, int, int, int]]] = [[] for _ in images]
    number = [0] * len(images)      # annotations met so far, per image
    lost: list[str] = []
    for a in doc["annotations"]:
        # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
        if not isinstance(a, dict) or not _whole(a.get("image_id")) or a["image_id"] not in plane_of:
            continue
        k = plane_of[a["image_id"]]
        number[k] += 1              # counted whether or not it is painted: a box's number does not depend on params
        at = f"{where}: annotation {a.get('id')} of {images[k].base!r}"
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        if not (w > 0 and h > 0):
            raise ValueError(f"{at}: bbox {bbox}, read as [x, y, width, height], has no positive width and height")
        if mode == "instance":
            value = number[k]
            if value > ID_MAX:
                raise ValueError(f"{at}: the image has more than {ID_MAX} annotations, which do not fit uint16")
        else:
            category = a.get("category_id")
            if not _whole(category) or category not in value_of:
                if classes is None:
                    why = ("is not an id of categories[] in 1.." + str(ID_MAX) + " (0 is the background of the "
                           "planes). Give params.classes, the category names in the order of the values 1, 2, ... "
                           "their boxes are filled with")
                else:
                    why = ("is not the id of a category that params.classes names; every category that has a box "
                           "on the array's images is named there")
                raise ValueError(f"{at} has category_id {category!r}, which {why}. {offer}")
            value = value_of[category]
        ny, nx = images[k].size
        y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
        y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
        if not (y0 < y1 and x0 < x1):
            lost.append(f"annotation {a.get('id')} of {images[k].base!r} ({ny}x{nx}, height x width): bbox {bbox}")
            continue
        rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    if lost and outside is None:
        raise ValueError(f"{where}: {len(lost)} of the boxes of the array's {len(images)} images, read as "
                         "[x, y, width, height], cover no pixel of their image (they lie outside it, or between "
                         f"pixel centres): {_cut(lost)}. params.outside 'drop' leaves such boxes out")
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag of the first image directory of an Exif block (a TIFF header and its directories):
    the value of its one SHORT, or None where the block has no such tag or is not read as TIFF."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8 or int.from_bytes(exif[2:4], order) != 42:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]            # tag, type, count, value
        if len(entry) < 12:
            break
        if int.from_bytes(entry[:2], order) == ORIENTATION:
            short = int.from_bytes(entry[2:4], order) == 3 and int.from_bytes(entry[4:8], order) == 1
            return int.from_bytes(entry[8:10], order) if short else None
    return None


def _shown(img: np.ndarray, orientation: int) -> np.ndarray:
    """The stored pixels (Y, X, samples) as the Exif Orientation shows them, a view.

    The tag says where row 0 and column 0 of the stored pixels lie in the picture as shown: 1 top and left (as
    stored), 2 top and right, 3 bottom and right, 4 bottom and left, 5 left and top, 6 right and top, 7 right
    and bottom, 8 left and bottom. From 5 on, stored rows are shown as columns: height and width exchange."""
    if orientation == 2:
        return img[:, ::-1]
    if orientation == 3:
        return img[::-1, ::-1]
    if orientation == 4:
        return img[::-1]
    across = img.transpose(1, 0, 2)                 # shown[y, x] = stored[x, y]: 5
    if orientation == 6:
        return across[:, ::-1]                      # shown[y, x] = stored[Y - 1 - x, y]
    if orientation == 7:
        return across[::-1, ::-1]                   # shown[y, x] = stored[Y - 1 - x, X - 1 - y]
    if orientation == 8:
        return across[::-1]                         # shown[y, x] = stored[x, X - 1 - y]
    return across


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int, int | None]:
    """(height, width, samples, Exif Orientation or None) from the segments before the scan of an 8-bit JPEG:
    the size is that of the stored pixels, the Orientation that of the first Exif segment that has one. Nothing
    is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r})")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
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
        if marker in SOF:
            if pos + 10 > len(data):
                break
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


def _png_header(data: bytes, name: str) -> tuple[int, int, int, int | None]:
    """(height, width, samples, Orientation of an `eXIf` chunk or None) from the chunk headers of an 8-bit RGB
    PNG; nothing is inflated. Text chunks that keep an Exif profile as hex (ImageMagick's `Raw profile type
    exif`) and its `orNT` chunk are passed over: no viewer turns a picture by them."""
    depth, colour = data[24:26] if len(data) >= 33 and data[12:16] == b"IHDR" else (0, 0)
    if (depth, colour) != (8, 2):
        raise ValueError(f"{name}: a PNG of bit depth {depth} and colour type {colour} (0 grey, 2 RGB, 3 palette, "
                         "4 grey with alpha, 6 RGB with alpha); this snippet reads 8-bit RGB PNGs only, as the c "
                         "axis R, G, B")
    pos, orientation = 8, None
    while pos + 8 <= len(data):
        length, kind = int.from_bytes(data[pos:pos + 4], "big"), data[pos + 4:pos + 8]
        if kind == b"eXIf" and orientation is None:
            orientation = _orientation(data[pos + 8:pos + 8 + length])
        pos += 12 + length                              # length, type, data, CRC
    return int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big"), 3, orientation


class _Stack:
    """One image per z plane, all of one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file; see the README for the boxes
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's or PNG's density is a print size

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pixels(_Stack):
    """The images, a JPEG as its Exif Orientation shows it: (3, Y, X) per plane, c = R, G, B."""

    def __init__(self, io: IO, images: list[_Image], where: str) -> None:
        super().__init__()
        self._io, self._images, self._where = io, images, where
        self.axes = "zcyx"
        self.shape = (len(images), 3, *images[0].size)
        self.dtype = np.dtype("uint8")

    def _build(self, k: int) -> np.ndarray:
        image = self._images[k]
        data = _file(image.url, self._io).read_bytes()      # the harness inflates the member and checks its CRC
        png = data[:8] == PNG
        kind = "PNG" if png else "JPEG"
        ny, nx, samples, orientation = (_png_header if png else _jpeg_header)(data, image.url)
        if samples != 3:
            raise ValueError(f"{image.url}: a JPEG of {samples} sample{'s' * (samples != 1)}; this snippet reads "
                             "three-sample (colour) JPEGs only, as the c axis R, G, B")
        turn = orientation if orientation in SHOWS else 1       # no tag, 1, or a value that names no turn
        if png and turn != 1:
            raise ValueError(f"{image.url}: a PNG whose eXIf chunk has the Orientation {turn} (shown "
                             f"{SHOWS[turn]}); programs differ in whether they show a PNG turned, so this "
                             "snippet cannot tell which frame the box coordinates of the COCO file mean")
        shown = (nx, ny) if turn >= 5 else (ny, nx)
        if shown != image.size:
            stored = f"{image.url}: the {kind} is stored as {ny}x{nx} (height x width)"
            entry = f"its images[] entry in {self._where} says {image.size[0]}x{image.size[1]}"
            placed = "the array's shape and the boxes are placed by that entry"
            if turn == 1:
                tag = ("has no Exif Orientation tag" if orientation is None
                       else f"has the Exif Orientation {orientation}, which states no turn")
                if (nx, ny) == image.size:
                    raise ValueError(f"{stored} and {tag}, but {entry}, the stored size with height and width "
                                     "exchanged: the COCO file was written from the picture turned by a quarter, "
                                     "and the file does not say which way (clockwise or anticlockwise). The "
                                     f"turn is not guessed; {placed}, so this plane is not read")
                raise ValueError(f"{stored} and {tag}, but {entry}; {placed}, so the two must agree")
            as_stored = (" (the entry is the stored size: the COCO file was then written from the pixels as "
                         "stored, a frame this snippet does not read a turned file in)"
                         if (ny, nx) == image.size else "")
            raise ValueError(f"{stored} with the Exif Orientation {turn}, which shows it {SHOWS[turn]}, as "
                             f"{shown[0]}x{shown[1]}, but {entry}{as_stored}; {placed}, so the picture as shown "
                             "and the entry must agree")
        img = np.asarray(imagecodecs.png_decode(data) if png else imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.shape != (ny, nx, 3):
            raise ValueError(f"{image.url}: decoded as {img.dtype} {img.shape}, not uint8 ({ny}, {nx}, 3)")
        if turn != 1:
            img = _shown(img, turn)
        return np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Painted(_Stack):
    """The boxes of each image painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[np.ndarray], size: tuple[int, int]) -> None:
        super().__init__()
        self._boxes = boxes
        self.axes = "zyx"
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Each box filled over its pixels, largest first, so the smaller of two overlapping boxes is on top."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            plane[y0:y1, x0:x1] = value
        return plane


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode = params.get("boxes")
    urls = list(src.urls)
    if len(urls) != 2 or _split(urls[0])[1] is not None or any(ch in (_split(urls[1])[1] or "") for ch in GLOB_CHARS):
        raise ValueError("the binding gives two urls: first the zip that holds the images (a plain url; its members "
                         "are chosen by params.images, not by a `::<glob>`), then the COCO JSON that lists them (a "
                         f"plain url, or `<zip url>::<member>` for a file inside a zip); got {urls}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    idle = [key for key, fits in (("classes", mode == "semantic"), ("outside", mode is not None))
            if key in params and not fits]
    if idle:
        raise ValueError("params.classes belongs to params.boxes 'semantic' and params.outside to an array of "
                         f"boxes ('instance' or 'semantic'); this array has params.boxes {mode!r} and {idle}")
    zip_url, where = urls
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the first url is the zip that holds the images, "
                         "the second the COCO JSON") from e
    members = _pick(names, params.get("images"), zip_url)
    doc = _document(where, io)
    images = _of_size(_images(doc, members, zip_url, where), params.get("size"), where)
    if mode is None:
        return _Pixels(io, images, where)
    return _Painted(_boxes(doc, images, mode, params.get("classes"), params.get("outside"), where), images[0].size)
