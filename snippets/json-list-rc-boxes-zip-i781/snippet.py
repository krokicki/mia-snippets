"""Boxes from a JSON file that is a list of images, a member of the zip that holds the images: each entry names
its image and holds its objects,

    [{"image": {"pathname": "/images/<name>.png", "shape": {"r": 1200, "c": 1600, "channels": 3}, ...},
      "objects": [{"bounding_box": {"minimum": {"r": 1057, "c": 1440}, "maximum": {"r": 1158, "c": 1540}},
                   "category": "red blood cell"}, ...]}, ...]

and the array is the boxes painted on the images' grids, one image per z plane (`zyx`, uint16, 0 where no box
is). This is the layout of BBBC041's `training.json` and `test.json`. The images themselves are read by another
snippet; this one reads no picture.

`r` is a pixel row (y) and `c` a pixel column (x), counted from the image's top left corner; `minimum` and
`maximum` are the box's edges, so a box is the rows minimum.r to maximum.r - 1 and the columns minimum.c to
maximum.c - 1. `params.boxes` says what a box is filled with: its number among its image's objects (`instance`)
or the position of its `category` in `params.classes` (`semantic`).

An image's `pathname` is read from the folder of the JSON (`malaria/training.json` and `/images/a.png` are the
member `malaria/images/a.png`), and the planes are the listed images in the order of those member names as
strings, whatever the order of the list. A reader that sorts the same members by name has the same planes.

`open_array` reads the zip's directory and the JSON. `read` paints the region it is asked for and fetches
nothing.
"""
import json
import math
from collections import Counter
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 30          # folders, names, sizes, categories or boxes listed in an error before it is cut
ID_MAX = 65535      # the planes are uint16

Window = tuple[int, int, int | slice]       # of one axis: first index, one past the last, the index into that run


class _Image(NamedTuple):
    """One plane: what the JSON says of one image."""
    member: str                 # the zip member its pathname names
    pathname: str               # image.pathname as written
    size: tuple[int, int]       # image.shape.r, image.shape.c: height, width
    objects: list               # objects[] as written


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
    """The zip member at `url`, staged whole. It is one request for its own bytes; where the server gives no
    range, its zip is staged whole once and the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        io.fetch(_split(url)[0])
        return io.fetch(url)


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds: one pattern per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _document(url: str, io: IO) -> list:
    """The JSON at `url`, parsed: a list of images."""
    try:
        doc = json.loads(_file(url, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the url is the JSON file that lists the images "
                         "with their boxes") from None
    if not isinstance(doc, list):
        what = (f"an object with the keys {_cut(sorted(map(str, doc)))}" if isinstance(doc, dict)
                else type(doc).__name__)
        raise ValueError(f"{url}: the JSON is {what}, not a list of images; this snippet reads a list of "
                         "{image: {pathname, shape: {r, c}}, objects: [{bounding_box: {minimum: {r, c}, "
                         "maximum: {r, c}}, category}]} entries (a COCO file, an object with images[], "
                         "categories[] and annotations[], has snippets of its own)")
    if not doc:
        raise ValueError(f"{url}: the JSON list is empty, so the array would have no plane")
    return doc


def _images(doc: list, names: list[str], where: str) -> list[_Image]:
    """The entries of the list as images, in the order of the zip members their pathnames name, as strings.

    A pathname is read from the folder of the JSON, with or without a leading `/`. An entry that is not an image
    with a pathname, a shape and a list of objects raises, and so do a pathname that two entries have and the
    pathnames that name no member of the zip."""
    zip_url, member = _split(where)
    folder = str(member).rpartition("/")[0]
    held = set(names)
    out: list[_Image] = []
    lone: list[str] = []
    seen: set[str] = set()
    for n, entry in enumerate(doc):
        image = entry.get("image") if isinstance(entry, dict) else None
        shape = image.get("shape") if isinstance(image, dict) else None
        if not (isinstance(image, dict) and isinstance(image.get("pathname"), str) and image["pathname"].strip("/")
                and isinstance(shape, dict) and all(_whole(shape.get(k)) and shape[k] > 0 for k in ("r", "c"))
                and isinstance(entry.get("objects"), list)):
            raise ValueError(f"{where}: entry {n} of the list is not {{image: {{pathname, shape: {{r, c}}}}, "
                             f"objects: [...]}} with whole-number r and c: {str(entry)[:200]}")
        pathname = image["pathname"]
        name = (f"{folder}/" if folder else "") + pathname.lstrip("/")
        if name in seen:
            raise ValueError(f"{where}: two entries of the list have the image {pathname!r}; an image is one "
                             "plane and its objects are in one entry")
        seen.add(name)
        if name not in held:
            lone.append(pathname)
        out.append(_Image(name, pathname, (shape["r"], shape["c"]), entry["objects"]))
    if lone:
        raise ValueError(f"{where} lists {len(out)} images, and {len(lone)} of them are no member of {zip_url} "
                         f"when their pathname is read from the JSON's folder {folder + '/'!r} (the first would "
                         f"be {(folder + '/' if folder else '') + lone[0].lstrip('/')!r}): {_cut(lone)}. The "
                         "planes are ordered by the member names of the images, so each must be a member. The "
                         f"zip holds: {_offers(names)}")
    return sorted(out, key=lambda image: image.member)


def _of_size(images: list[_Image], size: object, where: str) -> list[_Image]:
    """The images of the array: those of `size` ([height, width]), or all of them when they have one size and
    none is given. Any other case raises with the sizes the JSON states and the number of images of each."""
    count = Counter(image.size for image in images)
    offer = (f"{where} states these [height, width] (image.shape r, c) for its {len(images)} images (with the "
             "number of images): "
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


def _values(images: list[_Image], classes: object, where: str) -> dict[str, int]:
    """category -> the value its boxes are filled with: the 1-based position of its name in `classes`.

    Every category that an object of the array's images has must be named; a name that none of them has is
    allowed, so that one list gives the files of one dataset the same values. Raises with the categories of the
    array's images and the number of objects of each when `classes` is missing or leaves one of them out."""
    found: Counter[str] = Counter()
    for image in images:
        for n, obj in enumerate(image.objects):
            if not (isinstance(obj, dict) and isinstance(obj.get("category"), str)):
                raise ValueError(f"{where}: object {n + 1} of {image.pathname!r} has no `category` text, which "
                                 f"params.boxes 'semantic' fills its box with: {str(obj)[:200]}")
            found[obj["category"]] += 1
    order = sorted(found, key=lambda name: (-found[name], name))
    offer = (f"the objects of the {len(images)} images of {where} have the categories (with the number of "
             "objects) " + _cut([f"{name!r} ({found[name]})" for name in order])
             + "; as params.classes, the most frequent first: " + json.dumps(order[:SHOWN], ensure_ascii=False))
    if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
            and len(set(classes)) == len(classes) and len(classes) <= ID_MAX):
        raise ValueError("params.boxes 'semantic' needs params.classes, a list of different category names: a box "
                         "is filled with the 1-based position of its category in it, and the other arrays of the "
                         f"dataset are given the same list. Got {str(classes)[:200]}; {offer}")
    unnamed = [name for name in order if name not in classes]
    if unnamed:
        raise ValueError(f"params.classes {classes} does not name {unnamed}, and every category that an object "
                         f"of the array's images has must be named: {offer}")
    return {name: k + 1 for k, name in enumerate(classes)}


def _edges(obj: object) -> tuple[float, float, float, float] | None:
    """(minimum.r, minimum.c, maximum.r, maximum.c) of an object's bounding_box, or None when it has none."""
    box = obj.get("bounding_box") if isinstance(obj, dict) else None
    low, high = (box.get("minimum"), box.get("maximum")) if isinstance(box, dict) else (None, None)
    if not (isinstance(low, dict) and isinstance(high, dict)):
        return None
    edges = (low.get("r"), low.get("c"), high.get("r"), high.get("c"))
    return edges if all(_number(v) for v in edges) else None


def _boxes(images: list[_Image], mode: str, classes: object, where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in painting order: largest first, by the
    area (maximum.r - minimum.r) * (maximum.c - minimum.c), objects[] order among equals.

    `minimum` and `maximum` are edges in pixels from the image's top left corner, r down and c right, so a box
    covers the pixels whose centre lies between them: rows [ceil(minimum.r - 0.5), ceil(maximum.r - 0.5)) and the
    columns likewise, which for whole numbers is [minimum.r, maximum.r) x [minimum.c, maximum.c). A box that
    reaches beyond its image (an edge below 0, a maximum.r above shape.r or a maximum.c above shape.c) or covers
    no pixel is not what this layout holds: such boxes raise together and nothing is clipped or left out."""
    value_of = _values(images, classes, where) if mode == "semantic" else {}
    out: list[np.ndarray] = []
    wrong: list[str] = []
    for image in images:
        ny, nx = image.size
        if mode == "instance" and len(image.objects) > ID_MAX:
            raise ValueError(f"{where}: {image.pathname!r} has {len(image.objects)} objects, more than the "
                             f"{ID_MAX} numbers a uint16 plane holds")
        rows: list[tuple[float, int, int, int, int, int]] = []
        for n, obj in enumerate(image.objects):
            edges = _edges(obj)
            at = f"object {n + 1} of {image.pathname!r} ({ny}x{nx})"
            if edges is None:
                raise ValueError(f"{where}: {at} has no bounding_box {{minimum: {{r, c}}, maximum: {{r, c}}}} of "
                                 f"four numbers: {str(obj)[:200]}")
            r0, c0, r1, c1 = edges
            y0, x0, y1, x1 = (math.ceil(v - 0.5) for v in edges)
            if r0 < 0 or c0 < 0 or r1 > ny or c1 > nx:
                wrong.append(f"{at}: minimum r {r0:g}, c {c0:g}, maximum r {r1:g}, c {c1:g} (beyond the image)")
            elif y0 >= y1 or x0 >= x1:
                wrong.append(f"{at}: minimum r {r0:g}, c {c0:g}, maximum r {r1:g}, c {c1:g} (no pixel)")
            else:
                value = n + 1 if mode == "instance" else value_of[obj["category"]]
                rows.append((float(r1 - r0) * float(c1 - c0), y0, x0, y1, x1, value))
        ordered = sorted(rows, key=lambda b: -b[0])     # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    if wrong:
        raise ValueError(f"{where}: {len(wrong)} of the boxes of the array's {len(images)} images do not lie on "
                         "their image when minimum and maximum are read as edges in pixels, r down from the top "
                         f"and c right from the left (image height x width given): {_cut(wrong)}. This snippet "
                         "paints a box as written, and neither clips nor leaves out")
    return out


def _window(key: int | slice, n: int) -> Window:
    """The run [first, last + 1) of an axis of length `n` that `key` takes its indices from, and the index into
    that run which gives what `key` gives of the axis. An integer out of range raises IndexError, as numpy."""
    if not isinstance(key, slice):
        k = range(n)[key]
        return k, k + 1, 0
    picked = range(n)[key]
    if not picked:
        return 0, 0, slice(None)
    return min(picked[0], picked[-1]), max(picked[0], picked[-1]) + 1, slice(None, None, picked.step)


class _Painted:
    """The boxes of each image painted on its plane: uint16, 0 where no box is."""
    # a plane costs no bytes (the JSON was read at open) and any region of it is painted alone; `plane` says
    # that the harness may take a plane whole to look for an annotation on it
    access = "plane"
    voxel_size_nm = None        # the JSON states no pixel size
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, boxes: list[np.ndarray], size: tuple[int, int]) -> None:
        self._boxes = boxes
        self.shape = (len(boxes), *size)

    def _paint(self, k: int, y: Window, x: Window) -> np.ndarray:
        """Rows y[0]..y[1] and columns x[0]..x[1] of plane k: each box filled over its pixels there, largest
        first, so the smaller of two overlapping boxes is on top."""
        out = np.zeros((y[1] - y[0], x[1] - x[0]), self.dtype)
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            y0, x0, y1, x1 = max(y0, y[0]), max(x0, x[0]), min(y1, y[1]), min(x1, x[1])
            if y0 < y1 and x0 < x1:
                out[y0 - y[0]:y1 - y[0], x0 - x[0]:x1 - x[0]] = value
        return out[y[2], x[2]]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y = _window(region.get("y", slice(None)), self.shape[1])
        x = _window(region.get("x", slice(None)), self.shape[2])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._paint(range(self.shape[0])[z], y, x)       # IndexError when out of range, like numpy
        planes = [self._paint(k, y, x) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty((y[1] - y[0], x[1] - x[0]), self.dtype)[y[2], x[2]].shape), self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode = params.get("boxes")
    urls = list(src.urls)
    member = _split(urls[0])[1] if len(urls) == 1 else None
    if not member or any(ch in member for ch in GLOB_CHARS):
        raise ValueError("the binding gives one url, `<zip url>::<member>`: the JSON file that lists the images "
                         "of its zip with their boxes (a file inside the zip that holds the images, because the "
                         f"planes are ordered by the images' member names; no glob); got {urls}")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} ('instance': a box is filled with its 1-based "
                         "number among its image's objects; 'semantic': with the 1-based position of its "
                         f"category in params.classes), got {mode!r}")
    if mode != "semantic" and "classes" in params:
        raise ValueError("params.classes belongs to params.boxes 'semantic'; with 'instance' a box is filled "
                         "with its number and its category is not read")
    where = urls[0]
    zip_url = _split(where)[0]
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the url is `<zip url>::<member>`, the JSON file "
                         "inside the zip that holds the images") from e
    if member not in names:
        raise ValueError(f"{member!r} is no member of {zip_url}, which holds: {_offers(names)}")
    images = _of_size(_images(_document(where, io), names, where), params.get("size"), where)
    return _Painted(_boxes(images, mode, params.get("classes"), where), images[0].size)
