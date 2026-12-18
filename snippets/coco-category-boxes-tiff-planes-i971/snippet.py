"""The `bbox` annotations of one MS COCO JSON, painted on the planes of the image files a raw array holds one per
z plane (single-page TIFFs that are members of the zip the JSON is in, in the example).

The urls are the COCO JSON and then the image files, written as the raw array's urls, so the planes are the
raw's planes in the raw's order: the urls in binding order, a glob's files sorted by name as a string, which is
how `io.expand` returns them. A plane is the `images[]` entry whose `file_name` has its file's name; nothing is
read from a number in the name, so `SNAP-003217-0030.tif` and `SNAP-011924-0030.tif` are two planes.

No image file is read. The planes' height and width are what `images[]` state for the array's images, which
must agree. A box is COCO's `[x, y, width, height]`, filled with its number among its image's read boxes
(`params.boxes` instance) or with its `category_id` (semantic). `params.categories` names the categories whose
boxes are read, so that a class can be left out or be a label array of its own.

Some annotations of the example were drawn as rectangles turned against the image's axes: their `segmentation`
is that rectangle's four corners and their `bbox` the upright box around it, more than twice its size.
`params.rotated` says which of the two is painted for them ('rectangle' or 'bbox'); a file that has such
annotations raises without it.

`open_array` reads the JSON whole and the names of the image files (a zip's directory). `read` paints from
memory.
"""
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from typing import NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
ROTATED = ("rectangle", "bbox")
EPS = 1e-9          # a corner on a row or column is on it
GLOB_CHARS = "*?["
SHOWN = 12          # names, sizes or categories listed in an error before it is cut
ID_MAX = 65535      # the label is uint16
BINARY_MAGIC = (b"PK\x03\x04", b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+", b"\x89PNG", b"\xff\xd8\xff")
Region = dict[str, int | slice]


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _path(url: str) -> str:
    """The path a file has in its container: the member name of a member url, else the url itself."""
    return (_split(url)[1] or url.split("?", 1)[0]).replace("\\", "/")


def _base(name: str) -> str:
    """A file's name without its folders, as a member name, a url or a COCO file_name writes it."""
    return name.replace("\\", "/").rsplit("/", 1)[-1]


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _offers(names: list[str]) -> str:
    """What a zip or folder holds, as globs a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        if name.endswith("/"):
            continue
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())], 30)


def _files(urls: list[str], io: IO) -> list[str]:
    """The image files in plane order: each url expanded (a glob's files sorted by name) in binding order."""
    files: list[str] = []
    for url in urls:
        container, member = _split(url)
        if member is not None and any(ch in member for ch in GLOB_CHARS):
            names = io.list(container)
            # as io.expand matches: case kept, `*` also crosses `/`
            if not any(not n.endswith("/") and fnmatchcase(n, member) for n in names):
                raise ValueError(f"the image url {url} matches no file of {container}, which holds: "
                                 f"{_offers(names)}")
        files.extend(io.expand(url))
    if len(set(files)) != len(files):
        twice = [u for u, n in Counter(files).items() if n > 1]
        raise ValueError(f"the image urls (after glob expansion) name {len(twice)} files more than once, e.g. "
                         f"{twice[0]}; a file is one plane")
    return files


def _document(url: str, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url or a zip member, deflated or stored), parsed."""
    try:
        with io.open(url) as fh:
            data = fh.read()
    except NeedsFetch:      # a deflated member: io inflates it and checks its CRC
        data = io.fetch(url).read_bytes()
    if data.startswith(BINARY_MAGIC):
        raise ValueError(f"{url} is not a JSON document (it starts {data[:4]!r}): the first url is the COCO JSON, "
                         "the image files come after it")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        keys = sorted(doc)[:SHOWN] if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}: not a COCO JSON, which is an object with an `images` list (it holds {keys})")
    return doc


def _entries(doc: dict, files: list[str], where: str) -> list[dict]:
    """The images[] entry of each plane's file: the one whose file_name has the file's name. Where several
    entries have that name (one file name in two folders), the one whose file_name is the end of the file's path."""
    listed: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if isinstance(entry, dict) and isinstance(entry.get("file_name"), str):
            listed.setdefault(_base(entry["file_name"]), []).append(entry)
    lone = [_base(_path(u)) for u in files if _base(_path(u)) not in listed]
    if lone:
        raise ValueError(f"{where} lists {sum(len(v) for v in listed.values())} images in images[] (file_name e.g. "
                         f"{_cut(sorted(listed)[:3])}), and {len(lone)} of the {len(files)} files the image urls "
                         f"stand for are not among them: {_cut(lone)}. A plane takes its size and its boxes from "
                         "its images[] entry, so the image urls must stand for files this COCO file lists (and "
                         "for image files only: end a glob in their extension)")
    out: list[dict] = []
    for url in files:
        path = _path(url)
        found = listed[_base(path)]
        if len(found) > 1:      # the folders decide, where the file_name writes them
            found = [e for e in found if f"/{path}".endswith("/" + e["file_name"].replace("\\", "/").lstrip("/"))]
        if len(found) != 1:
            names = [repr(e["file_name"]) for e in listed[_base(path)]]
            raise ValueError(f"{where}: {len(names)} images[] entries have the file name of {url} "
                             f"({_cut(names)}) and {'none' if not found else 'more than one'} of them is the end "
                             "of its path; the plane's size and boxes are then not one image's")
        entry = found[0]
        if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width"))):
            raise ValueError(f"{where}: the images[] entry of {_base(path)!r} has no whole-number id, height and "
                             f"width: {str(entry)[:200]}")
        out.append(entry)
    # an annotation names its image by id: an id of the array's images that another images[] entry has, too, would
    # give one plane the boxes of two images
    ids = Counter(e.get("id") for e in doc["images"] if isinstance(e, dict) and _whole(e.get("id")))
    for entry in out:
        if ids[entry["id"]] != 1:
            raise ValueError(f"{where}: {ids[entry['id']]} images[] entries have the id {entry['id']} (one is "
                             f"{entry['file_name']!r}); an annotation names its image by id, so it must be one "
                             "image's")
    return out


def _grid(entries: list[dict], where: str) -> tuple[int, int]:
    """The one (height, width) that images[] state for the array's images; several raise, each with its files."""
    names: dict[tuple[int, int], list[str]] = {}
    for entry in entries:
        names.setdefault((entry["height"], entry["width"]), []).append(_base(entry["file_name"]))
    if len(names) != 1:
        sizes = sorted(names, key=lambda s: (-len(names[s]), s))
        raise ValueError(f"{where}: images[] state {len(sizes)} sizes [height, width] for the {len(entries)} images "
                         "of this array, and an array has one: "
                         + "; ".join(f"[{h}, {w}] for {len(names[h, w])} ({_cut(names[h, w], 4)})"
                                     for h, w in sizes[:SHOWN])
                         + ("; ..." if len(sizes) > SHOWN else "")
                         + ". Bind the images of each size as an array of their own, raw and label with the same "
                         "image urls")
    return next(iter(names))


def _chosen(doc: dict, wanted: object, mine: set[int], where: str) -> set[int] | None:
    """The category ids that params.categories names, or None when it is left out (every box is read). A name
    that is not the name of exactly one category raises with the file's categories and the number of boxes each
    has on the array's images."""
    if wanted is None:
        return None
    cats = [c for c in doc["categories"] if isinstance(c, dict) and _whole(c.get("id"))] \
        if isinstance(doc.get("categories"), list) else []
    if not cats:
        raise ValueError(f"{where}: no `categories` list with whole-number ids; params.categories chooses boxes "
                         "by the name categories[] gives their category_id, and must be left out for this file")
    offer = _offer(doc, cats, mine, where)
    if not isinstance(wanted, list) or not wanted or not all(isinstance(n, str) for n in wanted):
        raise ValueError("params.categories must be a list of category names, e.g. "
                         f"{[c.get('name') for c in cats][:1]} (leave it out for the boxes of every category), "
                         f"got {wanted!r}. {offer}")
    ids: set[int] = set()
    for name in wanted:
        named = [c["id"] for c in cats if c.get("name") == name]
        if len(named) != 1 or wanted.count(name) != 1 or sum(c["id"] == named[0] for c in cats) != 1:
            fault = ("not the name of a category (names are matched exactly, case included)" if not named else
                     f"the name of {len(named)} categories; a name must be exactly one category's" if len(named) > 1
                     else "in the list more than once" if wanted.count(name) != 1 else
                     f"a category whose id {named[0]} another category has, too")
            raise ValueError(f"params.categories names {name!r}, which is {fault}. {offer}")
        ids.add(named[0])
    return ids


def _offer(doc: dict, cats: list[dict], mine: set[int], where: str) -> str:
    """The file's categories as `id: name (boxes on the array's images)`: what params.categories chooses from."""
    count = Counter(a.get("category_id") for a in doc.get("annotations") or []
                    if isinstance(a, dict) and _whole(a.get("image_id")) and a["image_id"] in mine
                    and _whole(a.get("category_id")))
    return (f"{where} has the categories (id: name, boxes on this array's {len(mine)} images): "
            + _cut([f"{c['id']}: {c.get('name')!r} ({count[c['id']]})" for c in sorted(cats, key=lambda c: c["id"])],
                   30))


def _ring(a: dict) -> list[tuple[float, float]] | None:
    """The four corners (x, y) of an annotation whose `segmentation` is one ring of four corners that is not an
    upright rectangle: a rectangle turned against the image's axes. None for every other annotation."""
    seg = a.get("segmentation")
    if not (isinstance(seg, list) and len(seg) == 1 and isinstance(seg[0], list) and len(seg[0]) == 8 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in seg[0])):
        return None
    xs, ys = seg[0][0::2], seg[0][1::2]
    if len(set(xs)) <= 2 and len(set(ys)) <= 2:
        return None             # upright: the bbox again
    return list(zip(xs, ys))


def _spans(ring: list[tuple[float, float]], ny: int, nx: int) -> tuple[int, np.ndarray]:
    """The pixels of a turned rectangle as (first row, per row [first column, end column)), cut to the image.

    The corners are pixel indices (in the example an upright ring's corners are the first and the last pixel of
    its bbox), so a pixel belongs to the rectangle when its index (x, y) lies in or on the ring: each row is
    filled from the leftmost to the rightmost point the ring has on it."""
    ys = [y for _, y in ring]
    r0, r1 = max(math.ceil(min(ys) - EPS), 0), min(math.floor(max(ys) + EPS), ny - 1)
    rows = np.arange(r0, r1 + 1, dtype=np.float64)
    lo, hi = np.full(len(rows), np.inf), np.full(len(rows), -np.inf)
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        if abs(by - ay) < EPS:                          # an edge along a row lies on it from end to end
            on = np.abs(rows - ay) < EPS
            x0, x1 = np.full(len(rows), min(ax, bx)), np.full(len(rows), max(ax, bx))
        else:
            t = (rows - ay) / (by - ay)
            on = (t >= -EPS) & (t <= 1 + EPS)
            x0 = x1 = ax + np.clip(t, 0, 1) * (bx - ax)
        lo, hi = np.where(on, np.minimum(lo, x0), lo), np.where(on, np.maximum(hi, x1), hi)
    filled = np.isfinite(lo)
    first = np.clip(np.ceil(np.where(filled, lo, 0) - EPS), 0, nx).astype(np.int64)
    end = np.clip(np.floor(np.where(filled, hi, -1) + EPS) + 1, first, nx).astype(np.int64)
    return r0, np.stack([first, end], axis=1)


class _Shape(NamedTuple):
    """One annotation as it is painted."""
    pixels: int                     # the pixels it covers: the painting order
    box: tuple[int, int, int, int]  # y0, x0, y1, x1: the rows and columns it lies in
    value: int
    spans: np.ndarray | None        # a turned rectangle's [first column, end column) of each row; None for a box


def _shapes(doc: dict, entries: list[dict], grid: tuple[int, int], mode: str, chosen: set[int] | None,
            rotated: str | None, where: str) -> list[list[_Shape]]:
    """Per plane, the read annotations of its image in painting order: the one that covers most pixels first,
    annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner.
    It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x [ceil(x - 0.5),
    ceil(x + width - 0.5)), i.e. each edge moved to the nearest pixel edge. The part beyond the image is cut; an
    annotation that keeps no pixel raises. With `rotated` 'rectangle', an annotation whose `segmentation` is a
    turned rectangle is that rectangle instead of its bbox; without `rotated` such annotations raise."""
    if not isinstance(doc.get("annotations"), list):
        raise ValueError(f"{where}: no `annotations` list, so there are no boxes to paint")
    known: set[int] = set()
    if mode == "semantic" or chosen is not None:
        if not isinstance(doc.get("categories"), list):
            raise ValueError(f"{where}: no `categories` list; params.boxes 'semantic' fills a box with its "
                             "category_id, which must be an id of categories[] (params.boxes 'instance' needs none)")
        known = {c["id"] for c in doc["categories"] if isinstance(c, dict) and _whole(c.get("id"))}
    ny, nx = grid
    plane_of = {entry["id"]: k for k, entry in enumerate(entries)}
    out: list[list[_Shape]] = [[] for _ in entries]
    read, turned, ring_pixels, bbox_pixels, example = 0, 0, 0, 0, ""
    for a in doc["annotations"]:
        # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
        if not isinstance(a, dict) or not _whole(a.get("image_id")) or a["image_id"] not in plane_of:
            continue
        k = plane_of[a["image_id"]]
        at = f"{where}: annotation {a.get('id')} of {_base(entries[k]['file_name'])!r}"
        category = a.get("category_id")
        if known and (not _whole(category) or category not in known):
            raise ValueError(f"{at} has category_id {category!r}, which is not an id of categories[] (it has the "
                             f"ids {_cut([str(i) for i in sorted(known)])}); "
                             + ("params.categories cannot say whether its box is one of the chosen"
                                if chosen is not None else "a box without a class has no semantic value"))
        if chosen is not None and category not in chosen:
            continue            # a box of another category: not painted and not counted, whatever it holds
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        y0, x0 = max(math.ceil(y - 0.5), 0), max(math.ceil(x - 0.5), 0)
        y1, x1 = min(math.ceil(y + h - 0.5), ny), min(math.ceil(x + w - 0.5), nx)
        if not (w > 0 and h > 0 and y0 < y1 and x0 < x1):
            raise ValueError(f"{at}: bbox {bbox}, read as [x, y, width, height], covers no pixel of the {nx}x{ny} "
                             "(width x height) image: it is empty or lies outside it")
        pixels, spans = (y1 - y0) * (x1 - x0), None
        ring = _ring(a)
        read += 1
        if ring is not None:
            r0, rows = _spans(ring, ny, nx)
            inside = int((rows[:, 1] - rows[:, 0]).sum())
            turned, ring_pixels, bbox_pixels = turned + 1, ring_pixels + inside, bbox_pixels + pixels
            example = example or f"{at[len(where) + 2:]}: bbox {bbox}, segmentation {a['segmentation']}"
            if rotated == "rectangle":
                if not inside:
                    raise ValueError(f"{at}: the turned rectangle of its segmentation {a['segmentation']} covers "
                                     f"no pixel of the {nx}x{ny} (width x height) image")
                keep = np.flatnonzero(rows[:, 1] > rows[:, 0])
                rows, r0 = rows[keep[0]:keep[-1] + 1], r0 + int(keep[0])
                filled = rows[rows[:, 1] > rows[:, 0]]
                y0, y1, x0, x1 = r0, r0 + len(rows), int(filled[:, 0].min()), int(filled[:, 1].max())
                pixels, spans = inside, rows
        if mode == "instance":
            value = len(out[k]) + 1         # numbered in annotations[] order, from 1, among the image's read boxes
            if value > ID_MAX:
                raise ValueError(f"{at}: the image has more than {ID_MAX} read annotations, which do not fit "
                                 "uint16")
        else:
            value = category
            if not 1 <= value <= ID_MAX:
                raise ValueError(f"{at} has category_id {value}, which is not in 1..{ID_MAX}: 0 is the label's "
                                 "background, so params.boxes 'semantic' cannot fill a box with it. Read this "
                                 "file with params.boxes 'instance', one array per class with params.categories")
        out[k].append(_Shape(pixels, (y0, x0, y1, x1), value, spans))
    if turned and rotated is None:
        raise ValueError(f"{where}: {turned} of the {read} read annotations have a `segmentation` of one "
                         "four-corner ring that is not upright: a rectangle turned against the image's axes, of "
                         "which `bbox` is the upright box around it. Together these rectangles hold "
                         f"{ring_pixels / bbox_pixels:.0%} of the pixels of their bboxes. The first is {example}. "
                         f"params.rotated says what is painted for them, one of {ROTATED}: 'rectangle' fills the "
                         "turned rectangle, 'bbox' the bbox as written (every other annotation is its bbox "
                         "either way)")
    # stable: of two annotations that cover as many pixels the later one is painted last
    return [sorted(shapes, key=lambda shape: -shape.pixels) for shapes in out]


class _Painted:
    """The boxes of each image painted on its plane: uint16, 0 where no box is."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    voxel_size_nm = None        # COCO states no pixel size
    access = "plane"            # a plane costs no bytes; the harness may take one whole and look for a box on it

    def __init__(self, shapes: list[list[_Shape]], grid: tuple[int, int]) -> None:
        self._shapes = shapes
        self.shape = (len(shapes), *grid)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted

    def _plane(self, k: int) -> np.ndarray:
        """Each annotation filled over its pixels, the largest first, so that of two that overlap the smaller one
        is on top."""
        if self._last is None or self._last[0] != k:
            plane = np.zeros(self.shape[1:], self.dtype)
            for shape in self._shapes[k]:
                y0, x0, y1, x1 = shape.box
                if shape.spans is None:
                    plane[y0:y1, x0:x1] = shape.value
                else:
                    columns = np.arange(x0, x1)
                    plane[y0:y1, x0:x1][(columns >= shape.spans[:, :1]) & (columns < shape.spans[:, 1:])] = shape.value
            self._last = (k, plane)
        return self._last[1]

    def read(self, region: Region) -> np.ndarray:
        idx = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


def open_array(src: Source, io: IO) -> Array:
    params, urls = src.params, list(src.urls)
    mode, wanted, rotated = params.get("boxes"), params.get("categories"), params.get("rotated")
    if len(urls) < 2 or any(ch in (_split(urls[0])[1] or "") for ch in GLOB_CHARS):
        raise ValueError("the urls are the COCO JSON (one file: a plain url or a zip member, no glob) and then the "
                         "image files its boxes lie on, written as the urls of the raw array this label pairs "
                         f"with (a glob, or the files one by one); got {urls}")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes is needed and must be one of {BOX_MODES}: 'instance' fills each box with "
                         "its number among its image's read boxes, 'semantic' with its category_id; got "
                         f"{mode!r}")
    if rotated is not None and rotated not in ROTATED:
        raise ValueError(f"params.rotated must be one of {ROTATED} (what is painted for an annotation whose "
                         "`segmentation` is a rectangle turned against the image's axes: that rectangle, or its "
                         f"bbox as written), or be left out for a file without such annotations; got {rotated!r}")
    where = urls[0]
    doc = _document(where, io)
    files = _files(urls[1:], io)
    entries = _entries(doc, files, where)
    grid = _grid(entries, where)
    chosen = _chosen(doc, wanted, {entry["id"] for entry in entries}, where)
    return _Painted(_shapes(doc, entries, grid, mode, chosen, rotated, where), grid)
