"""JPEG images of differing height and width, members of one zip, and the one MS COCO JSON beside them that lists
every image with its size and its `bbox` annotations: one image per z plane, or its boxes painted on the same
plane.

An array has one shape, so every plane is a canvas: the largest `height` and the largest `width` that the COCO
file's `images[]` state for the array's images. A file sits unchanged at the top left of its plane (file pixel
(y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the plane is 0.
Nothing is cropped or resampled.

The one url names the zip. `params.images` is a pattern over its member names (`params.exclude` leaves members
out again) and `params.annotations` the member that is the COCO JSON. A member is the `images[]` entry whose
`file_name` has its base name. The planes are the matched members in the natural order of their base names
(`2.jpeg` before `10.jpeg`). Without `params.boxes` the array is the images (a colour JPEG's samples as c); with
it the array is the boxes, each `[x, y, width, height]` filled with its number among its image's boxes
(`instance`) or with its `category_id` (`semantic`). `params.categories` names the categories whose boxes are
painted, so that each class can be an array of its own; the boxes of the other categories are then left out and
not counted. No `segmentation` is needed or read.

`open_array` reads the zip's directory, the COCO JSON and, for the images, the first JPEG's header: the sizes
come from the COCO file, not from the other JPEGs. `read` decodes the images it is asked for and refuses one
whose size is not what the COCO file says.
"""
import json
import math
import re
from collections import Counter
from fnmatch import fnmatchcase
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 30          # folders, names or ids listed in an error before it is cut
ID_MAX = 65535      # the boxes are uint16
HEAD = 1 << 16      # bytes of a JPEG read at a time until its frame header is found (it follows the APPn segments)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Image(NamedTuple):
    """One plane: a zip member and what the COCO file says of it."""
    info: ZipInfo
    base: str                   # the member's name without its folder: the images[].file_name it is
    name: str                   # <zip url>::<member>, for errors
    id: int                     # images[].id
    size: tuple[int, int]       # images[].height, images[].width


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a deflated inner zip, a server without
    Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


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


def _pick(names: list[str], pattern: object, exclude: object, url: str) -> dict[str, str]:
    """The members `pattern` matches and no `exclude` pattern does, by base name. A missing pattern, one that
    matches nothing or two files of one name, and an `exclude` pattern that leaves nothing out raise."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the JPEGs, "
                         f"e.g. 'folder/*.jpg'. {url} holds: {_offers(names)}")
    if exclude is None:
        exclude = []
    if not isinstance(exclude, list) or not all(isinstance(e, str) and e for e in exclude):
        raise ValueError("params.exclude must be a list of fnmatch patterns over the zip's member names (members "
                         f"that params.images matches and this array leaves out), got {exclude!r}")
    matched = sorted(n for n in names if fnmatchcase(n, pattern))
    if not matched:
        raise ValueError(f"params.images {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    idle = [e for e in exclude if not any(fnmatchcase(n, e) for n in matched)]
    if idle:
        raise ValueError(f"params.exclude {idle} match none of the {len(matched)} members that params.images "
                         f"{pattern!r} matches (a member's whole name is matched, folders included), e.g. "
                         f"{_cut(matched[:3])}")
    by_base: dict[str, str] = {}
    for name in matched:
        if any(fnmatchcase(name, e) for e in exclude):
            continue
        if _base(name) in by_base:
            raise ValueError(f"params.images {pattern!r} matches two files named {_base(name)!r} "
                             f"({by_base[_base(name)]}, {name}); the COCO file names an image by its file name, "
                             f"so one array holds one folder. {url} holds: {_offers(names)}")
        by_base[_base(name)] = name
    if not by_base:
        raise ValueError(f"params.exclude {exclude} leaves none of the {len(matched)} members that params.images "
                         f"{pattern!r} matches")
    return by_base


def _document(zf: ZipFile, infos: dict[str, ZipInfo], member: object, url: str) -> dict:
    """The COCO JSON `member` of the zip, parsed. A missing or unknown member raises with the zip's JSON files."""
    jsons = sorted(n for n in infos if n.lower().endswith(".json"))
    offer = (f"its .json members are: {_cut(jsons)}" if jsons else
             f"it has no .json member; it holds: {_offers(list(infos))}")
    if not isinstance(member, str) or not member:
        raise ValueError("params.annotations is required: the name of the zip member that is the COCO JSON of "
                         f"the images. In {url}, {offer}")
    if member not in infos:
        raise ValueError(f"params.annotations {member!r} is no member of {url} (the whole member name is needed, "
                         f"not a pattern); {offer}")
    where = f"{url}::{member}"
    try:
        doc = json.loads(zf.read(infos[member]).decode("utf-8-sig"))    # zipfile inflates it and checks its CRC
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{where}: not a UTF-8 JSON document: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{where}: not a COCO JSON (an object with an `images` list)")
    return doc


def _images(doc: dict, members: dict[str, str], infos: dict[str, ZipInfo], url: str, where: str) -> list[_Image]:
    """The matched members as planes, in the natural order of their base names, each with the id, height and
    width of the images[] entry whose file_name has its base name."""
    listed: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if isinstance(entry, dict) and isinstance(entry.get("file_name"), str):
            listed.setdefault(_base(entry["file_name"].replace("\\", "/")), []).append(entry)
    lone = sorted((b for b in members if b not in listed), key=_natural)
    if lone:
        raise ValueError(f"{where} lists {len(listed)} file names in images[] (e.g. "
                         f"{_cut(sorted(listed, key=_natural)[:3])}), and {len(lone)} of the {len(members)} "
                         f"members that params.images matches are not among them: {_cut(lone)}. Every plane "
                         "takes its size and its boxes from the COCO file, so narrow params.images or leave "
                         "those members out with params.exclude")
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
        out.append(_Image(infos[members[base]], base, f"{url}::{members[base]}", entry["id"],
                          (entry["height"], entry["width"])))
    return out


def _chosen(doc: dict, wanted: object, images: list[_Image], where: str) -> set[int] | None:
    """The category ids that params.categories names, or None when it is left out (every box is painted). A name
    that is not the name of exactly one category raises with the file's categories and the number of boxes each
    has on the array's images."""
    if wanted is None:
        return None
    cats = [c for c in doc["categories"] if isinstance(c, dict) and _whole(c.get("id"))] \
        if isinstance(doc.get("categories"), list) else []
    if not cats:
        raise ValueError(f"{where}: no `categories` list with whole-number ids; params.categories chooses boxes "
                         "by the name categories[] gives their category_id, and must be left out for this file")
    mine = {image.id for image in images}
    count = Counter(a.get("category_id") for a in doc.get("annotations") or []
                    if isinstance(a, dict) and _whole(a.get("image_id")) and a["image_id"] in mine
                    and _whole(a.get("category_id")))
    offer = (f"{where} has the categories (id: name, boxes on this array's {len(images)} images): "
             + _cut([f"{c['id']}: {c.get('name')!r} ({count[c['id']]})" for c in sorted(cats, key=lambda c: c["id"])]))
    if not isinstance(wanted, list) or not wanted or not all(isinstance(n, str) for n in wanted):
        raise ValueError("params.categories must be a list of category names, e.g. "
                         f"{[c.get('name') for c in cats][:1]} (leave it out for the boxes of every category), "
                         f"got {wanted!r}. {offer}")
    ids: set[int] = set()
    for name in wanted:
        named = [c["id"] for c in cats if c.get("name") == name]
        if len(named) != 1 or wanted.count(name) != 1:
            fault = ("in the list more than once" if len(named) == 1 else
                     "not the name of a category (names are matched exactly, case included)" if not named else
                     f"the name of {len(named)} categories; a name must be exactly one category's")
            raise ValueError(f"params.categories names {name!r}, which is {fault}. {offer}")
        ids.add(named[0])
    return ids


def _boxes(doc: dict, images: list[_Image], mode: str, chosen: set[int] | None, where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in painting order: largest first, by the
    area width * height that `bbox` gives, annotations[] order among equals. With `chosen`, the category ids
    params.categories names, only the boxes of those categories: the others are neither painted nor counted.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), i.e. each edge moved to the nearest pixel edge. The part beyond the image is cut; a box
    that keeps no pixel raises."""
    if not isinstance(doc.get("annotations"), list):
        raise ValueError(f"{where}: no `annotations` list, so there are no boxes to paint")
    known: set[int] = set()
    if mode == "semantic" or chosen is not None:
        if not isinstance(doc.get("categories"), list):
            raise ValueError(f"{where}: no `categories` list; params.boxes 'semantic' fills a box with its "
                             "category_id, which must be an id of categories[]")
        known = {c["id"] for c in doc["categories"] if isinstance(c, dict) and _whole(c.get("id"))}
    plane_of = {image.id: k for k, image in enumerate(images)}
    rows: list[list[tuple[float, int, int, int, int, int]]] = [[] for _ in images]
    for a in doc["annotations"]:
        # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
        if not isinstance(a, dict) or not _whole(a.get("image_id")) or a["image_id"] not in plane_of:
            continue
        k = plane_of[a["image_id"]]
        at = f"{where}: annotation {a.get('id')} of {images[k].base!r}"
        if chosen is not None:
            if not _whole(a.get("category_id")) or a["category_id"] not in known:
                raise ValueError(f"{at} has category_id {a.get('category_id')!r}, which is not an id of "
                                 f"categories[] (it has the ids {_cut([str(i) for i in sorted(known)])}); "
                                 "params.categories cannot say whether its box is one of the chosen")
            if a["category_id"] not in chosen:
                continue        # a box of another category: not painted and not counted, whatever it holds
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        ny, nx = images[k].size
        y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
        y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
        if not (w > 0 and h > 0 and y0 < y1 and x0 < x1):
            raise ValueError(f"{at}: bbox {bbox}, read as [x, y, width, height], covers no pixel of the {nx}x{ny} "
                             "(width x height) image: it is empty or lies outside it")
        if mode == "instance":
            value = len(rows[k]) + 1        # numbered in annotations[] order, from 1, among the image's read boxes
            if value > ID_MAX:
                raise ValueError(f"{at}: the image has more than {ID_MAX} annotations, which do not fit uint16")
        else:
            value = a.get("category_id")
            if not _whole(value) or not 1 <= value <= ID_MAX or value not in known:
                raise ValueError(f"{at} has category_id {value!r}, which is not an id of categories[] in "
                                 f"1..{ID_MAX} (categories[] has the ids {_cut([str(i) for i in sorted(known)])}); "
                                 "a box without a class has no semantic value")
        rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, samples) from the start-of-frame segment of an 8-bit JPEG, or None when `data`, the start
    of the file, ends before that segment does; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: not a JPEG marker at byte {pos}, before any start-of-frame segment")
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9])
        if marker in (0xDA, 0xD9):                      # start of scan, end of image: no frame header came before
            raise ValueError(f"{name}: a JPEG without a start-of-frame segment")
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


class _Stack:
    """One image per z plane, each plane a canvas of zeros with the image's grid at its top left."""
    access = "plane"            # any y/x region of a plane costs its whole file; see the README for the boxes
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's density is a print size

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
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, zf: ZipFile, images: list[_Image], canvas: tuple[int, int]) -> None:
        super().__init__()
        self._zip, self._images = zf, images
        self._samples = self._check(0, self._header(0))
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(images), *((3,) if self._samples == 3 else ()), *canvas)
        self.dtype = np.dtype("uint8")

    def _bytes(self, k: int) -> bytes:
        return self._zip.read(self._images[k].info)     # zipfile inflates the member and checks its CRC

    def _header(self, k: int) -> tuple[int, int, int]:
        """(height, width, samples) of file k, reading no more of it than up to its start-of-frame segment."""
        image, data = self._images[k], b""
        with self._zip.open(image.info) as member:
            while piece := member.read(HEAD):
                data += piece
                found = _jpeg_header(data, image.name)
                if found is not None:
                    return found
        raise ValueError(f"{image.name}: no JPEG start-of-frame segment in its {len(data)} bytes")

    def _check(self, k: int, found: tuple[int, int, int]) -> int:
        """The sample count of file k, whose (height, width, samples) must be what the COCO file says."""
        ny, nx, samples = found
        image = self._images[k]
        if samples not in (1, 3):
            raise ValueError(f"{image.name}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != image.size:
            raise ValueError(f"{image.name}: the JPEG is {ny}x{nx} (height x width) but the COCO file's images[] "
                             f"entry says {image.size[0]}x{image.size[1]}; the canvas and the boxes are placed by "
                             "that entry, so the two must agree")
        return samples

    def _build(self, k: int) -> np.ndarray:
        image, data = self._images[k], self._bytes(k)
        if data[:3] != b"\xff\xd8\xff":
            raise ValueError(f"{image.name} is not a JPEG (starts {data[:4]!r})")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.ndim not in (2, 3):
            raise ValueError(f"{image.name}: decoded as {img.dtype} {img.shape}; this snippet reads 8-bit grey "
                             "(Y, X) and colour (Y, X, 3) JPEGs only")
        samples = self._check(k, (img.shape[0], img.shape[1], 1 if img.ndim == 2 else img.shape[2]))
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{image.name}: a {kinds[samples]} JPEG, but the array's first file is "
                             f"{kinds[self._samples]}; all files of one array must agree")
        ny, nx = image.size
        plane = np.zeros(self.shape[1:], self.dtype)
        if samples == 1:
            plane[:ny, :nx] = img
        else:
            plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        return plane


class _Painted(_Stack):
    """The boxes of each image painted on its plane: uint16, 0 where no box is and beyond the image."""

    def __init__(self, boxes: list[np.ndarray], canvas: tuple[int, int]) -> None:
        super().__init__()
        self._boxes = boxes
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Each box filled over its pixels, largest first, so the smaller of two overlapping boxes is on top."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            plane[y0:y1, x0:x1] = value
        return plane


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, wanted = params.get("boxes"), params.get("categories")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError("the binding gives one url, the zip that holds the images and their COCO JSON (got "
                         f"{list(src.urls)}); the members go in params.images and params.annotations")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and wanted is not None:
        raise ValueError(f"params.categories {wanted!r} chooses boxes, and this array has no params.boxes, so it "
                         f"is the images; give it params.boxes, one of {BOX_MODES}, or leave params.categories out")
    url = src.urls[0]
    try:
        zf = _open_zip(url, io)
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the images and their COCO "
                         "JSON") from e
    infos = {i.filename: i for i in zf.infolist() if not i.is_dir()}
    members = _pick(list(infos), params.get("images"), params.get("exclude"), url)
    doc = _document(zf, infos, params.get("annotations"), url)
    where = f"{url}::{params['annotations']}"
    images = _images(doc, members, infos, url, where)
    canvas = (max(image.size[0] for image in images), max(image.size[1] for image in images))
    if mode is None:
        return _Pixels(zf, images, canvas)
    return _Painted(_boxes(doc, images, mode, _chosen(doc, wanted, images, where), where), canvas)
