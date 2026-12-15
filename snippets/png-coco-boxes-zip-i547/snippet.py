"""PNG images, members of one zip, and an MS COCO JSON that lists some or all of them with their size and their
`bbox` annotations (a member of the zip or a file of its own): the images the JSON lists as one array, one image
per z plane, or their boxes painted on the same planes.

The COCO file says which images the array holds. `params.images` is a pattern over the zip's member names that
says where the PNGs lie; a member is the `images[]` entry whose `file_name` has its base name. The planes are the
listed images, in the natural order of their names, and a matched member that the file does not list is not in
the array: one folder of images serves several COCO files, each listing its split. A listed image without a
matched member raises.

An array has one shape and holds the listed images of one size, `params.size` ([height, width]), as `images[]`
state it; a set of one size needs no `size`. Without `params.boxes` the array is the images (the samples of an RGB
PNG as c); with it the array is the boxes, each `[x, y, width, height]` filled with its number among its image's
annotations (`instance`) or with its class (`semantic`). No `segmentation` is needed or read. A box that covers
no pixel of its image (one of no width or height, one outside the image) raises, or is left out with
`params.empty: drop`.

`open_array` reads the zip's directory and the JSON and, for an array of images, the first image's file for what
its header says: the bit depth, and grey or RGB. `read` fetches the PNG of each plane it is asked for, one zip
member at a time.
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
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 33       # the signature and the IHDR chunk
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SAMPLES = {0: 1, 2: 3}      # the colour types this snippet reads, and their samples per pixel


class _Image(NamedTuple):
    """One plane: a zip member and what the COCO file says of it."""
    url: str                    # <zip url>::<member>
    base: str                   # the member's name without its folder: the images[].file_name it is
    id: int                     # images[].id
    size: tuple[int, int]       # images[].height, images[].width


class _Header(NamedTuple):
    """What a PNG's IHDR says."""
    size: tuple[int, int]       # height, width
    depth: int                  # bits per sample
    colour: int                 # colour type

    @property
    def kind(self) -> str:
        return f"{self.depth}-bit {COLOUR_TYPES.get(self.colour, f'colour type {self.colour}')}"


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


def _pick(names: list[str], pattern: object, url: str) -> dict[str, list[str]]:
    """The members `pattern` matches, by base name. A missing pattern and one that matches nothing raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the PNGs, "
                         f"e.g. 'folder/*.png'. {url} holds: {_offers(names)}")
    by_base: dict[str, list[str]] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        by_base.setdefault(_base(name), []).append(name)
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


def _images(doc: dict, members: dict[str, list[str]], pattern: str, names: list[str], zip_url: str,
            where: str) -> list[_Image]:
    """The images[] entries in the natural order of their file names (by base name), each with its id, height
    and width and the matched member that has its name. A matched member that images[] does not list is left
    out; a listed image without a matched member raises."""
    listed: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str) and entry["file_name"]):
            raise ValueError(f"{where}: an images[] entry without a file_name: {str(entry)[:200]}")
        listed.setdefault(_base(entry["file_name"].replace("\\", "/")), []).append(entry)
    if not listed:
        raise ValueError(f"{where}: images[] is empty, so the array would have no plane")
    order = sorted(listed, key=_natural)
    lone = [base for base in order if base not in members]
    if lone:
        raise ValueError(f"{where} lists {len(listed)} images in images[], and {len(lone)} of them are not among "
                         f"the {len(members)} file names that params.images {pattern!r} matches in {zip_url} "
                         f"(e.g. {_cut(sorted(members, key=_natural)[:3])}): {_cut(lone)}. The planes are the "
                         "images that the COCO file lists, each read from the matched member of its file name "
                         f"(without folders), so params.images must match them all. The zip holds: "
                         f"{_offers(names)}")
    out: list[_Image] = []
    by_id: dict[int, str] = {}
    for base in order:
        if len(listed[base]) != 1:
            raise ValueError(f"{where}: {len(listed[base])} images[] entries have the file name {base!r} "
                             "(without folders); the image's size and boxes are then not one")
        if len(members[base]) != 1:
            raise ValueError(f"params.images {pattern!r} matches {len(members[base])} files named {base!r} "
                             f"({_cut(members[base])}); the COCO file names an image by its file name, so the "
                             f"pattern matches one folder. {zip_url} holds: {_offers(names)}")
        entry = listed[base][0]
        if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width"))):
            raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number id, height and width: "
                             f"{str(entry)[:200]}")
        if entry["id"] in by_id:
            raise ValueError(f"{where}: images[] gives the id {entry['id']} to {by_id[entry['id']]!r} and to "
                             f"{base!r}; an annotation names its image by id")
        by_id[entry["id"]] = base
        out.append(_Image(f"{zip_url}::{members[base][0]}", base, entry["id"], (entry["height"], entry["width"])))
    return out


def _of_size(images: list[_Image], size: object, where: str) -> list[_Image]:
    """The images of the array: those of `size` ([height, width]), or all of them when they have one size and
    none is given. Any other case raises with the sizes the COCO file states and the number of images of each."""
    count = Counter(image.size for image in images)
    offer = (f"{where} states these [height, width] for its {len(images)} images (with the number of images): "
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


def _boxes(doc: dict, images: list[_Image], mode: str, classes: object, empty: object,
           where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in painting order: largest first, by the
    area width * height that `bbox` gives, annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), i.e. each edge moved to the nearest pixel edge. The part beyond the image is cut. The
    boxes that cover no pixel (a width or height of 0, a box outside the image or between pixel centres) raise
    together, or are left out with `empty` 'drop'. A negative width or height always raises."""
    if empty not in (None, "drop"):
        raise ValueError("params.empty must be 'drop' (boxes that cover no pixel of their image are left out) "
                         f"or left out (such a box raises), got {empty!r}")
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
        ny, nx = images[k].size
        at = f"annotation {a.get('id')} of {images[k].base!r} (number {number[k]} of its image, {ny}x{nx})"
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{where}: {at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        if w < 0 or h < 0:
            raise ValueError(f"{where}: {at}: bbox {bbox}, read as [x, y, width, height], has a negative width or "
                             "height; this snippet reads COCO's [x, y, width, height] and no corner pairs")
        if mode == "instance":
            value = number[k]
            if value > ID_MAX:
                raise ValueError(f"{where}: {at}: the image has more than {ID_MAX} annotations, which do not fit "
                                 "uint16")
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
                raise ValueError(f"{where}: {at} has category_id {category!r}, which {why}. {offer}")
            value = value_of[category]
        y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
        y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
        if not (y0 < y1 and x0 < x1):
            why = ("no width or height" if w == 0 or h == 0 else
                   "outside the image" if y >= ny or x >= nx or y + h <= 0 or x + w <= 0 else
                   "between pixel centres")
            lost.append(f"{at}: bbox {bbox} ({why})")
            continue
        rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    if lost and empty is None:
        raise ValueError(f"{where}: {len(lost)} of the boxes of the array's {len(images)} images, read as "
                         "[x, y, width, height], cover no pixel of their image (height x width given): "
                         f"{_cut(lost)}. params.empty 'drop' leaves such boxes out; the other boxes of their "
                         "images keep their numbers")
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


def _png_header(data: bytes, name: str) -> _Header:
    """A PNG's IHDR, which is its first chunk; nothing is decoded. Anything but 8- or 16-bit grey or RGB raises,
    saying what the file is."""
    if data[:8] != PNG_MAGIC:
        raise ValueError(f"{name} is not a PNG (starts {data[:4]!r}); params.images matches the PNGs")
    if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    header = _Header((int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big")), data[24], data[25])
    if header.colour not in SAMPLES or header.depth not in (8, 16):
        raise ValueError(f"{name}: a {header.kind} PNG; this snippet reads 8- and 16-bit grey and RGB PNGs only "
                         "(no palette, no alpha, no 1-, 2- or 4-bit samples)")
    return header


class _Stack:
    """One image per z plane, all of one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file; see the README for the boxes
    # COCO states no pixel size and a PNG's pHYs is a print density. A PNG may state one in a comment, and of one
    # array's files some do and some do not (README), so an array of many files states none
    voxel_size_nm = None

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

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
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) for RGB ones (c = R, G, B)."""

    def __init__(self, io: IO, images: list[_Image], where: str) -> None:
        super().__init__()
        self._io, self._images, self._where = io, images, where
        # the first image's file, for its IHDR: the array's bit depth and samples. Nothing is decoded
        with _file(images[0].url, io).open("rb") as fh:
            self._header = self._check(0, fh.read(PNG_HEAD))
        rgb = SAMPLES[self._header.colour] == 3
        self.axes = "zcyx" if rgb else "zyx"
        self.shape = (len(images), *((3,) if rgb else ()), *images[0].size)
        self.dtype = np.dtype("uint8" if self._header.depth == 8 else "uint16")

    def _check(self, k: int, data: bytes) -> _Header:
        """The IHDR of image k, whose height and width must be what its images[] entry says."""
        image = self._images[k]
        header = _png_header(data, image.url)
        if header.size != image.size:
            raise ValueError(f"{image.url}: the PNG is {header.size[0]}x{header.size[1]} (height x width) but its "
                             f"images[] entry in {self._where} says {image.size[0]}x{image.size[1]}; the array's "
                             "shape and the boxes are placed by that entry, so the two must agree")
        return header

    def _build(self, k: int) -> np.ndarray:
        image = self._images[k]
        data = _file(image.url, self._io).read_bytes()      # the harness inflates the member and checks its CRC
        header = self._check(k, data)
        if header != self._header:
            raise ValueError(f"{image.url}: a {header.kind} PNG, but the array's first image "
                             f"({self._images[0].base}) is {self._header.kind}; all images of one array must agree")
        img = np.asarray(imagecodecs.png_decode(data))
        rgb = SAMPLES[header.colour] == 3
        want = (*image.size, 3) if rgb else image.size
        if img.dtype != self.dtype or img.shape != want:
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{image.url}: decoded as {img.dtype} {img.shape}, not the {self.dtype} {want} its "
                             "header announces (a transparency chunk?); this snippet reads plain grey and RGB "
                             "PNGs only")
        return np.ascontiguousarray(np.moveaxis(img, 2, 0)) if rgb else img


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
        raise ValueError("the binding gives two urls: first the zip that holds the PNGs (a plain url; its members "
                         "are chosen by params.images, not by a `::<glob>`), then the COCO JSON that lists them (a "
                         f"plain url, or `<zip url>::<member>` for a file inside a zip); got {urls}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    idle = [key for key, fits in (("classes", mode == "semantic"), ("empty", mode is not None))
            if key in params and not fits]
    if idle:
        raise ValueError("params.classes belongs to params.boxes 'semantic' and params.empty to an array of "
                         f"boxes ('instance' or 'semantic'); this array has params.boxes {mode!r} and {idle}")
    zip_url, where = urls
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the first url is the zip that holds the PNGs, "
                         "the second the COCO JSON") from e
    pattern = params.get("images")
    members = _pick(names, pattern, zip_url)
    doc = _document(where, io)
    images = _of_size(_images(doc, members, str(pattern), names, zip_url, where), params.get("size"), where)
    if mode is None:
        return _Pixels(io, images, where)
    return _Painted(_boxes(doc, images, mode, params.get("classes"), params.get("empty"), where), images[0].size)
