"""Rectangles from the ROI files of a zip of image folders: each folder holds its images (TIFF) and ONE JSON
with the ROIs of all of them,

    {"dataset_id": 465,
     "rois": [{"image_id": 66011, "image_name": "FieldPos000_EDOF_RGB.tiff",
               "roi": [{"shape": "rectangle", "type": "FASTMAL:WHITE_CELL", "x": 834.0, "y": 76.0,
                        "width": 118.0, "height": 120.0, "shape_id": 13146, "user_id": 55}, ...]}, ...]}

and the array is the rectangles of the chosen `types` painted on the images' grids, one image per z plane (`zyx`,
uint16, 0 where no rectangle is). This is the layout of the FASTMAL thick blood films (figshare 12173568). The
images are read by another snippet; this one reads no picture.

`x` and `y` are the rectangle's top left corner in pixels of the image, x to the right and y down, and `width`
and `height` its extent, so it covers the pixels whose centres lie in [y, y + height) and [x, x + width).
`params.boxes` says what a rectangle is filled with: its number among its image's painted rectangles
(`instance`) or the position of its `type` in `params.types` (`semantic`).

`image_name` is a file of the JSON's own folder. The planes are the TIFF members (`.tif`, `.tiff`) of the folders
of the JSON files, in the order of their member names as strings, found from the zip's directory: a reader that
sorts the same members by name has the same planes. A TIFF that its folder's JSON does not list is a plane
without rectangles.

The JSON states no image size: `params.size` gives the grid. `open_array` reads the zip's directory and the
JSON files and checks every painted rectangle; `read` paints the region it is asked for and fetches nothing.
"""
import json
import math
from collections import Counter
from zipfile import BadZipFile

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
IMAGE_EXTS = (".tif", ".tiff")      # what a plane is: a member of a JSON's folder with one of these extensions
GLOB_CHARS = "*?["
SHOWN = 30          # names, types or rectangles listed in an error before it is cut
ID_MAX = 65535      # the planes are uint16

Window = tuple[int, int, int | slice]       # of one axis: first index, one past the last, the index into that run


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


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


def _json_members(urls: list[str], io: IO) -> tuple[str, list[str], list[str]]:
    """(zip url, its file members, the JSON members the urls stand for, sorted). Every url is
    `<zip url>::<member or glob>` of one zip."""
    parts = [_split(url) for url in urls]
    zips = sorted({zip_url for zip_url, _ in parts})
    if not urls or len(zips) != 1 or any(not member for _, member in parts):
        raise ValueError("the binding gives the ROI JSON files as `<zip url>::<member or glob>` urls of one zip, "
                         "the zip that holds the images beside them (the planes are the image members of the "
                         f"JSON files' folders, which the zip's directory gives); got {urls}")
    try:
        names = [n for n in io.list(zips[0]) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zips[0]} is not read as a zip ({e}); the urls are `<zip url>::<member or glob>`, the "
                         "ROI JSON files inside the zip that holds the images") from e
    held = set(names)
    members: set[str] = set()
    for url, (_, member) in zip(urls, parts):
        if any(ch in str(member) for ch in GLOB_CHARS):
            try:
                found = [_split(u)[1] for u in io.expand(url)]
            except ValueError:
                found = []
        else:
            found = [member] if member in held else []
        if not found:
            raise ValueError(f"{member!r} names no member of {zips[0]}, which holds: {_offers(names)}")
        members.update(str(m) for m in found)
    return zips[0], names, sorted(members)


def _entries(url: str, io: IO) -> list[tuple[str, list]]:
    """The JSON at `url` as (image_name, roi[]) per entry of its `rois`. Every ROI is an object with a `type`
    text; nothing else of a ROI is looked at here."""
    try:
        doc = json.loads(io.fetch(url).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the urls are the ROI JSON files, one per "
                         "folder of images") from None
    form = "{rois: [{image_name, roi: [{type, shape: 'rectangle', x, y, width, height}, ...]}, ...]}"
    if not (isinstance(doc, dict) and isinstance(doc.get("rois"), list)):
        what = (f"an object with the keys {_cut(sorted(map(str, doc)))}" if isinstance(doc, dict)
                else f"a {type(doc).__name__}")
        raise ValueError(f"{url}: the JSON is {what}; this snippet reads one object per folder of images, {form}")
    out: list[tuple[str, list]] = []
    for n, entry in enumerate(doc["rois"]):
        if not (isinstance(entry, dict) and isinstance(entry.get("image_name"), str) and entry["image_name"]
                and isinstance(entry.get("roi"), list)):
            raise ValueError(f"{url}: entry {n} of `rois` is not {{image_name, roi: [...]}}: {str(entry)[:200]}")
        for k, roi in enumerate(entry["roi"]):
            if not (isinstance(roi, dict) and isinstance(roi.get("type"), str)):
                raise ValueError(f"{url}: ROI {k + 1} of {entry['image_name']!r} is not an object with a `type` "
                                 f"text: {str(roi)[:200]}")
        out.append((entry["image_name"], entry["roi"]))
    return out


def _planes(zip_url: str, names: list[str], jsons: list[str], io: IO) -> list[tuple[str, list]]:
    """(image member, its roi[]) per plane, in the order of the image members' names as strings.

    The images of a JSON are the TIFF members directly in its folder; one that the JSON does not list has no
    ROI. Two JSON files of one folder, an image_name that two entries have and an image_name that is no TIFF of
    the folder raise."""
    by_folder: dict[str, list[str]] = {}
    for name in names:
        folder, _, base = name.rpartition("/")
        if base.lower().endswith(IMAGE_EXTS):
            by_folder.setdefault(folder, []).append(base)
    rois: dict[str, list] = {}
    owner: dict[str, str] = {}
    for member in jsons:
        folder = member.rpartition("/")[0]
        where = f"{zip_url}::{member}"
        if folder in owner:
            raise ValueError(f"{owner[folder]!r} and {member!r} are two JSON files of one folder; this snippet "
                             "reads one ROI file per folder of images, so give the urls of one of each folder")
        owner[folder] = member
        prefix = f"{folder}/" if folder else ""
        images = by_folder.get(folder, [])
        for base in images:
            rois[prefix + base] = []
        lone: list[str] = []
        seen: set[str] = set()
        for image_name, roi in _entries(where, io):
            if image_name in seen:
                raise ValueError(f"{where}: two entries of `rois` have the image_name {image_name!r}; an image "
                                 "is one plane and its ROIs are in one entry")
            seen.add(image_name)
            if image_name in images:
                rois[prefix + image_name] = roi
            else:
                lone.append(image_name)
        if lone:
            raise ValueError(f"{where}: {len(lone)} of its {len(seen)} image_name values are no TIFF member "
                             f"(.tif, .tiff) of its folder {prefix!r} of the zip: {_cut(lone)}. The planes are "
                             f"the TIFF members of the JSON's folder, which has {len(images)}: "
                             f"{_cut(sorted(images))}. The zip holds: {_offers(names)}")
    if not rois:
        raise ValueError(f"the folders of the {len(jsons)} JSON files hold no TIFF member (.tif, .tiff), so the "
                         f"array would have no plane. The zip holds: {_offers(names)}")
    return sorted(rois.items())


def _types(planes: list[tuple[str, list]], types: object, where: str) -> list[str]:
    """`params.types` checked against the files: a list of different type texts, each the `type` of a ROI.
    Raises with the types of the files and the number of ROIs of each otherwise."""
    found: Counter[str] = Counter(roi["type"] for _, rois in planes for roi in rois)
    order = sorted(found, key=lambda name: (-found[name], name))
    offer = (f"the ROIs of the {len(planes)} images of {where} have the types (with the number of ROIs) "
             + (_cut([f"{name!r} ({found[name]})" for name in order]) or "none: no image has a ROI"))
    if not (isinstance(types, list) and types and all(isinstance(t, str) for t in types)
            and len(set(types)) == len(types)):
        raise ValueError("params.types is needed: the list of the ROI `type` texts whose rectangles are painted, "
                         "as the file writes them, e.g. " + json.dumps(order[:1] or ["<type>"]) + f". Got "
                         f"{str(types)[:200]}; {offer}")
    absent = [t for t in types if t not in found]
    if absent:
        raise ValueError(f"params.types names {absent}, the type of no ROI: {offer}")
    return list(types)


def _size(size: object, planes: list[tuple[str, list]], where: str) -> tuple[int, int]:
    """`params.size` as (height, width). The JSON states no image size, so a missing one raises with how far the
    rectangles reach, which is all that the files say of it."""
    if isinstance(size, list) and len(size) == 2 and all(_whole(v) and v > 0 for v in size):
        return size[0], size[1]
    reach = [(roi["y"] + roi["height"], roi["x"] + roi["width"]) for _, rois in planes for roi in rois
             if all(_number(roi.get(k)) for k in ("x", "y", "width", "height"))]
    far = (f"the rectangles of {where} reach down to y + height = {max(r[0] for r in reach):g} and right to "
           f"x + width = {max(r[1] for r in reach):g}, and some may reach past their image (params.overhang)"
           if reach else f"{where} has no rectangle")
    raise ValueError("params.size must be [height, width] in pixels, the size of every image and of the raw "
                     f"array this label pairs with, got {size!r}. The JSON states no image size; {far}")


def _boxes(planes: list[tuple[str, list]], size: tuple[int, int], types: list[str], mode: str, overhang: int,
           where: str) -> list[np.ndarray]:
    """Per plane, the rectangles of the chosen types as rows (y0, x0, y1, x1, value) in painting order: largest
    first by width * height, roi[] order among equals.

    A rectangle covers the pixels whose centres lie in it: rows [ceil(y - 0.5), ceil(y + height - 0.5)) and the
    columns likewise, which for whole numbers is [y, y + height) x [x, x + width). One that reaches past the grid
    is cut to it, and `overhang` declares the largest number of pixels by which any does: another number raises
    with what was found. One that is no rectangle of four numbers, or covers no pixel of the grid, raises."""
    ny, nx = size
    value_of = {t: k + 1 for k, t in enumerate(types)}
    out: list[np.ndarray] = []
    wrong: list[str] = []
    over: list[tuple[int, str]] = []
    for member, rois in planes:
        rows: list[tuple[float, int, int, int, int, int]] = []
        number = 0
        for n, roi in enumerate(rois):
            if roi["type"] not in value_of:
                continue
            number += 1
            at = f"ROI {n + 1} of {member!r} ({roi['type']})"
            edges = [roi.get(k) for k in ("y", "x", "height", "width")]
            if roi.get("shape") != "rectangle" or not all(_number(v) for v in edges):
                raise ValueError(f"{where}: {at} is not a rectangle {{shape: 'rectangle', x, y, width, height}} "
                                 f"of four numbers, the one shape this snippet paints: {str(roi)[:300]}")
            y, x, h, w = edges
            text = f"{at}: x {x:g}, y {y:g}, width {w:g}, height {h:g}"
            y0, x0, y1, x1 = (math.ceil(v - 0.5) for v in (y, x, y + h, x + w))
            beyond = max(-y0, -x0, y1 - ny, x1 - nx, 0)
            y0, x0, y1, x1 = max(y0, 0), max(x0, 0), min(y1, ny), min(x1, nx)
            if not (w > 0 and h > 0) or y0 >= y1 or x0 >= x1:
                wrong.append(text)
                continue
            if beyond:
                over.append((beyond, text))
            rows.append((float(w) * float(h), y0, x0, y1, x1, number if mode == "instance" else value_of[roi["type"]]))
        if number > ID_MAX:
            raise ValueError(f"{where}: {member!r} has {number} rectangles of the chosen types, more than the "
                             f"{ID_MAX} numbers a uint16 plane holds")
        ordered = sorted(rows, key=lambda b: -b[0])     # stable: of two equal rectangles the later one is on top
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    if wrong:
        raise ValueError(f"{where}: {len(wrong)} of the rectangles of the types {types} cover no pixel of the "
                         f"{ny}x{nx} grid of params.size when x, y are read as the top left corner in pixels, x "
                         f"right and y down, and width, height as the extent: {_cut(wrong)}. This snippet paints "
                         "a rectangle as written and leaves none out")
    furthest = max((b for b, _ in over), default=0)
    if furthest != overhang and not over:
        raise ValueError(f"{where}: no rectangle of the types {types} reaches past the {ny}x{nx} grid of "
                         f"params.size, and params.overhang says {overhang}: leave params.overhang out (0), it "
                         "declares the furthest that one does")
    if furthest != overhang:
        count = Counter(b for b, _ in over)
        raise ValueError(
            f"{where}: {len(over)} of the rectangles of the types {types} reach past the {ny}x{nx} grid of "
            f"params.size, the furthest by {furthest} pixels, and params.overhang says {overhang}: set overhang: "
            f"{furthest} if these are rectangles drawn across the border of their image (they are cut to the "
            "grid), and look at params.size if they are not. Pixels past the grid (number of rectangles): "
            + ", ".join(f"{b} ({n})" for b, n in sorted(count.items())) + ". The furthest: "
            + _cut([text for _, text in sorted(over, key=lambda o: -o[0])]))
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
    """The rectangles of each image painted on its plane: uint16, 0 where none is."""
    # a plane costs no bytes (the JSON files were read at open) and any region of it is painted alone; `plane`
    # says that the harness may take a plane whole to look for an annotation on it
    access = "plane"
    voxel_size_nm = None        # the JSON states no pixel size
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, boxes: list[np.ndarray], size: tuple[int, int]) -> None:
        self._boxes = boxes
        self.shape = (len(boxes), *size)

    def _paint(self, k: int, y: Window, x: Window) -> np.ndarray:
        """Rows y[0]..y[1] and columns x[0]..x[1] of plane k: each rectangle filled over its pixels there,
        largest first, so the smaller of two overlapping ones is on top."""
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
    mode, overhang = params.get("boxes"), params.get("overhang", 0)
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} ('instance': a rectangle is filled with its "
                         "1-based number among its image's rectangles of params.types, in roi[] order; "
                         f"'semantic': with the 1-based position of its type in params.types), got {mode!r}")
    if not (_whole(overhang) and overhang >= 0):
        raise ValueError("params.overhang must be a whole number of pixels, 0 or more: the furthest that a "
                         f"rectangle of params.types reaches past the grid of params.size, got {overhang!r}")
    zip_url, names, jsons = _json_members(list(src.urls), io)
    where = f"{zip_url}::{jsons[0]}" if len(jsons) == 1 else f"the {len(jsons)} JSON files of {zip_url}"
    planes = _planes(zip_url, names, jsons, io)
    types = _types(planes, params.get("types"), where)
    size = _size(params.get("size"), planes, where)
    return _Painted(_boxes(planes, size, types, mode, overhang, where), size)
