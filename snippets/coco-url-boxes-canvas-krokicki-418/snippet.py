"""The bounding boxes of MS COCO JSON files as label planes, one annotated image per z plane, for COCO files that
hold only `bbox` (no `segmentation`) and are not beside their images: the urls are the COCO files (one or
several, each a plain url or a zip member) and `params.images` lists the annotated images, the same files in the
same order as the raw array they label, so plane k of both is the k-th image.

No image is read. An image is found by its file name (the last step of its url) among the `images` entries of
all the COCO files; that entry gives the image's `height` and `width` and, through its `id`, the `annotations`
whose `bbox` is [x, y, width, height] in pixels of the image. Each box is filled with its 1-based number among
the image's annotations (ids: instance) or with its category id plus `params.category_offset` (ids: semantic),
0 where no box is.

Images of differing size share one array through `params.canvas` [height, width]: an image's boxes lie where a
canvas reader (jpeg-zip-canvas-glob and its kin) puts the image's pixels, the image centred on its plane, at row
(H - h) // 2 and column (W - w) // 2, and the rest of the plane is 0.

`open_array` stages and parses each COCO file once and checks every bound image's annotations; `read` paints
the boxes that meet the region it is asked for.
"""
import json
import math
from typing import NamedTuple

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
BBOX = ("xywh", "xyxy")
LISTS = ("images", "annotations", "categories")
SHOWN = 5           # names an error message quotes
TOP = 65535         # the largest value of the uint16 planes


def _whole(value: object) -> bool:
    return type(value) is int       # not bool, which is an int too


def _steps(url: str) -> list[str]:
    """The path steps of a file url: of the member for `<zip url>::<member>`, of the url's path otherwise."""
    _, sep, member = url.rpartition("::")
    return (member if sep else url.partition("://")[2].partition("/")[2]).split("/")


class _Entry(NamedTuple):
    """One element of a COCO file's `images`."""
    coco: "_Coco"
    file_name: str
    id: object
    height: object
    width: object


class _Coco:
    """One parsed COCO file: its categories, its `images` entries in file order and its annotations by image id."""

    def __init__(self, doc: object, url: str):
        self.url = url
        have = [k for k in LISTS if isinstance(doc, dict) and isinstance(doc.get(k), list)]
        if not isinstance(doc, dict) or len(have) != len(LISTS):
            raise ValueError(f"{url}: not a COCO file: it needs the lists `images`, `annotations` and "
                             f"`categories`, and has {have or 'none of them'}")
        self.categories: dict[int, str] = {}
        for c in doc["categories"]:
            if not (isinstance(c, dict) and _whole(c.get("id")) and isinstance(c.get("name"), str)) \
                    or c["id"] in self.categories:
                raise ValueError(f"{url}: a category needs a whole-number `id` of its own and a `name`, got "
                                 f"{str(c)[:120]}")
            self.categories[c["id"]] = c["name"]
        self.entries: list[_Entry] = []
        self.clashes: set[object] = set()               # image ids that entries of different file names share
        ids: dict[object, _Entry] = {}
        for im in doc["images"]:
            if not (isinstance(im, dict) and isinstance(im.get("file_name"), str)
                    and im["file_name"].split("/")[-1]):
                raise ValueError(f"{url}: an `images` entry has no `file_name`: {str(im)[:120]}")
            if type(im.get("id")) not in (int, str):
                raise ValueError(f"{url}: an `images` entry has no whole-number or string `id`: {str(im)[:120]}")
            entry = _Entry(self, im["file_name"], im["id"], im.get("height"), im.get("width"))
            known = ids.setdefault(entry.id, entry)
            if known is entry:
                self.entries.append(entry)
            elif known[1:] != entry[1:]:    # the same entry listed twice is one entry; this is another image
                self.entries.append(entry)
                self.clashes.add(entry.id)
        # an annotation of no image (image_id absent or null) is in no plane, whatever it holds
        self.annotations: dict[object, list[dict]] = {}
        for a in doc["annotations"]:
            if not isinstance(a, dict):
                raise ValueError(f"{url}: an element of `annotations` is not an object: {str(a)[:120]}")
            if type(a.get("image_id")) in (int, str):
                self.annotations.setdefault(a["image_id"], []).append(a)

    def listing(self) -> str:
        return ", ".join(f"{i}: {n!r}" for i, n in sorted(self.categories.items()))

    def chosen(self, names: list[str] | None) -> set[int]:
        """The ids of the categories named (all of them without names); a name must be exactly one category's."""
        if names is None:
            return set(self.categories)
        ids = set()
        for name in names:
            found = [i for i, n in self.categories.items() if n == name]
            if len(found) != 1:
                raise ValueError(f"{self.url}: params.categories names {name!r}, which is the name of "
                                 f"{len(found)} categories; the file's categories are {{{self.listing()}}}")
            ids.add(found[0])
        return ids


def _pixels(low: float, high: float) -> tuple[int, int]:
    """The pixels of an axis whose centre (index + 0.5) lies in [low, high), as a half-open index range. For
    whole-number edges that is [low, high); an edge a float's last digit off a whole number (862.0000000000001)
    gives the same pixels as the whole number."""
    return math.ceil(low - 0.5), math.ceil(high - 0.5)


def _boxes(entry: _Entry, chosen: set[int] | None, form: str, semantic: bool, offset: int) -> list[tuple]:
    """The boxes of the image `entry` lists, as (rows, columns, value) = ((r0, r1), (c0, c1), value) in pixels of
    the image, cut to the image, in the order they are painted: largest first, of equals the earlier in the
    file, so the smaller box and then the later one is on top. `chosen` is None when no category is looked at.
    A box that has no pixel inside the image is left out; its number stays unused."""
    coco, (height, width) = entry.coco, (entry.height, entry.width)
    where = f"{coco.url}: {entry.file_name!r}"
    if entry.id in coco.clashes:
        raise ValueError(f"{where}: its `images` entry shares the id {entry.id!r} with an entry of another file "
                         "name, so the file does not say whose the annotations with that image_id are")
    found, number = [], 0
    for a in coco.annotations.get(entry.id, ()):
        category = a.get("category_id")
        if chosen is not None:
            if not _whole(category) or category not in coco.categories:
                raise ValueError(f"{where}: annotation {a.get('id')!r} has category_id {category!r}, which is "
                                 f"none of the file's categories {{{coco.listing()}}}")
            if category not in chosen:
                continue
        number += 1
        bbox = a.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4
                and all(type(v) in (int, float) and math.isfinite(v) for v in bbox)):
            raise ValueError(f"{where}: annotation {a.get('id')!r} has no `bbox` of four finite numbers "
                             f"({str(bbox)[:80]}); this snippet fills boxes and reads no `segmentation`")
        x0, y0, x1, y1 = bbox if form == "xyxy" else (bbox[0], bbox[1], bbox[0] + bbox[2], bbox[1] + bbox[3])
        if not (x0 < x1 < math.inf and y0 < y1 < math.inf):
            raise ValueError(f"{where}: annotation {a.get('id')!r}: bbox {bbox} read as {form} is empty, "
                             f"reversed, or endless (x {x0:g}..{x1:g}, y {y0:g}..{y1:g}); is params.bbox right?")
        (r0, r1), (c0, c1) = _pixels(y0, y1), _pixels(x0, x1)
        size = (r1 - r0) * (c1 - c0)                    # the box's own pixels, before it is cut to the image
        r0, r1, c0, c1 = max(r0, 0), min(r1, height), max(c0, 0), min(c1, width)
        if r0 < r1 and c0 < c1:
            found.append((size, (r0, r1), (c0, c1), category + offset if semantic else number))
    if number > TOP and not semantic:
        raise ValueError(f"{where}: {number} annotations need instance ids above {TOP}; the array is uint16")
    found.sort(key=lambda box: -box[0])                 # stable: of equal sizes the later in the file is on top
    return [box[1:] for box in found]


def _span(key: int | slice, n: int) -> tuple[int, int, int | slice | np.ndarray]:
    """What `key` asks of an axis of length n: (low, high, index into [low, high)). An int index drops the axis
    and raises IndexError outside it, as numpy does."""
    if not isinstance(key, slice):
        k = range(n)[key]
        return k, k + 1, 0
    r = range(n)[key]
    if not len(r):
        return 0, 0, slice(0, 0)
    low = min(r[0], r[-1])
    return low, max(r[0], r[-1]) + 1, slice(None) if r.step == 1 else np.arange(r.start, r.stop, r.step) - low


class _Planes:
    """Filled boxes, one image per z plane, uint16. `boxes` holds every plane's boxes one after another as rows
    of r0, r1, c0, c1 on the plane's grid, in the order they are painted; plane k has the rows
    starts[k]..starts[k + 1] and paints row i with values[i]."""

    def __init__(self, grid: tuple[int, int], stacked: bool, boxes: np.ndarray, values: np.ndarray,
                 starts: np.ndarray):
        self._grid, self._boxes, self._values, self._starts = grid, boxes, values, starts
        self._n = len(starts) - 1
        self.axes = "zyx" if stacked else "yx"
        self.shape = ((self._n,) if stacked else ()) + grid
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # a COCO file states no pixel size
        # the unit of a read is one image's plane, which costs no bytes: the files were parsed at open. A region
        # of a plane is painted by itself, without the plane being built
        self.access = "plane"

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, yi = _span(region.get("y", slice(None)), self._grid[0])
        x0, x1, xi = _span(region.get("x", slice(None)), self._grid[1])

        def plane(k: int) -> np.ndarray:
            out = np.zeros((y1 - y0, x1 - x0), self.dtype)
            for i in range(int(self._starts[k]), int(self._starts[k + 1])):
                r0, r1, c0, c1 = (int(v) for v in self._boxes[i])
                if r0 < y1 and r1 > y0 and c0 < x1 and c1 > x0:
                    out[max(r0, y0) - y0:min(r1, y1) - y0, max(c0, x0) - x0:min(c1, x1) - x0] = self._values[i]
            return out[yi][..., xi]

        if "z" not in self.axes:
            return plane(0)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return plane(range(self._n)[z])             # IndexError when out of range, as numpy
        planes = [plane(k) for k in range(self._n)[z]]
        if not planes:                                  # an empty z range, as numpy
            return np.zeros((0, *np.zeros((y1 - y0, x1 - x0), bool)[yi][..., xi].shape), self.dtype)
        return np.stack(planes)


def _urls(given: list[str], io: IO, what: str) -> list[str]:
    urls = [u for url in given for u in io.expand(url)]
    if not urls:
        raise ValueError(f"{what} match no file")
    if len(set(urls)) != len(urls):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return urls


def _load(io: IO, url: str) -> object:
    """The JSON document at `url`, staged whole: a plain url, or a zip member (only the member is fetched)."""
    try:
        return json.loads(io.fetch(url).read_text(encoding="utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document, so not a COCO file: {e}") from None


def _find(urls: list[str], cocos: list[_Coco]) -> list[_Entry]:
    """The `images` entry of each image url, by file name."""
    listed: dict[str, list[_Entry]] = {}
    for coco in cocos:
        for entry in coco.entries:
            listed.setdefault(entry.file_name.split("/")[-1], []).append(entry)
    found, missing, several = [], [], []
    for url in urls:
        steps = _steps(url)
        entries = listed.get(steps[-1], [])
        if len(entries) > 1:    # entries of one name in several folders: the one whose folders the url ends in
            under = [e for e in entries if steps[-len(e.file_name.split("/")):] == e.file_name.split("/")]
            entries = under or entries
        if not entries:
            missing.append(steps[-1])
        elif len(entries) > 1:
            several.append((steps[-1], entries))
        else:
            found.append(entries[0])
    if missing:
        total = sum(len(c.entries) for c in cocos)
        raise ValueError(f"{len(missing)} of the {len(urls)} images of params.images have no `images` entry of "
                         f"their file name in {[c.url for c in cocos]}, e.g. {missing[:SHOWN]}; the files list "
                         f"{total} images, e.g. {[e.file_name for c in cocos for e in c.entries[:SHOWN]][:2 * SHOWN]}")
    if several:
        shown = "; ".join(f"{name}: " + ", ".join(
            f"id {e.id!r} ({e.file_name!r}, {len(e.coco.annotations.get(e.id, ()))} annotations) in "
            f"{e.coco.url.rpartition('/')[2]}" for e in es) for name, es in several[:SHOWN])
        raise ValueError(f"{len(several)} of the {len(urls)} images of params.images have more than one `images` "
                         f"entry of their file name ({shown}); one entry makes a plane and this snippet does not "
                         "choose: give only the COCO files that describe these images, one entry each")
    return found


def _grid(found: list[_Entry], canvas: list[int] | None) -> tuple[int, int]:
    """The (height, width) of every plane: the canvas, or without one the size all the images share."""
    sizes: dict[tuple, int] = {}
    for entry in found:
        if not (_whole(entry.height) and _whole(entry.width) and entry.height > 0 and entry.width > 0):
            raise ValueError(f"{entry.coco.url}: the `images` entry of {entry.file_name!r} states no height and "
                             f"width in whole pixels (height {entry.height!r}, width {entry.width!r}); the boxes "
                             "cannot be placed without them")
        sizes[(entry.height, entry.width)] = sizes.get((entry.height, entry.width), 0) + 1
    least = [max(s[0] for s in sizes), max(s[1] for s in sizes)]
    stated = f"their `images` entries state (height, width): number of images = {sizes}"
    if canvas is None:
        if len(sizes) != 1:
            raise ValueError(f"the images differ in size, so every plane needs params.canvas [height, width]; "
                             f"{stated}. The canvas is the paired raw array's (a canvas reader centres each image "
                             f"on it) and is at least {least}")
        return next(iter(sizes))
    if canvas[0] < least[0] or canvas[1] < least[1]:
        entry = next(e for e in found if e.height > canvas[0] or e.width > canvas[1])
        raise ValueError(f"{entry.file_name!r} is {entry.height}x{entry.width} (height x width), larger than "
                         f"params.canvas {canvas[0]}x{canvas[1]}; {stated}. The canvas is the paired raw array's "
                         f"and is at least {least}")
    return canvas[0], canvas[1]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    images, canvas, names = p.get("images"), p.get("canvas"), p.get("categories")
    ids, offset, form = p.get("ids", "instance"), p.get("category_offset"), p.get("bbox", "xywh")
    if not (isinstance(images, list) and images and all(isinstance(u, str) and u for u in images)):
        raise ValueError("params.images must list the urls (globs included) of the annotated images, the files of "
                         f"the raw array in its order, got {images!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if form not in BBOX:
        raise ValueError(f"params.bbox must be one of {BBOX} (xywh = COCO's [x, y, width, height], xyxy = corners "
                         f"[x1, y1, x2, y2]), got {form!r}")
    if offset is not None and (not _whole(offset) or ids != "semantic"):
        raise ValueError("params.category_offset is a whole number added to every category_id of ids: semantic, "
                         f"got {offset!r} with ids: {ids}")
    if names is not None and not (isinstance(names, list) and names and len(set(names)) == len(names)
                                  and all(isinstance(n, str) and n for n in names)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {names!r}")
    files = _urls(list(src.urls), io, "the urls")
    urls = _urls(images, io, "params.images")
    if set(files) & set(urls):
        raise ValueError(f"{sorted(set(files) & set(urls))[0]} is both a url and one of params.images; the urls "
                         "are the COCO files and params.images the annotated images")
    found = _find(urls, [_Coco(_load(io, url), url) for url in files])
    grid = _grid(found, canvas)
    used = list(dict.fromkeys(e.coco for e in found))           # the COCO files the images are in, in url order
    semantic, offset = ids == "semantic", offset or 0
    chosen = {c: c.chosen(names) for c in used} if semantic or names is not None else None
    if semantic:
        meanings = {tuple(sorted((i, c.categories[i]) for i in chosen[c])) for c in used}
        if len(meanings) != 1:
            raise ValueError(f"the COCO files give the categories different ids: {sorted(meanings)}; with ids: "
                             "semantic a value would mean different things in different planes")
        known = [i for i, _ in next(iter(meanings))]            # empty for files without a category
        low, high = min(known, default=1), max(known, default=1)
        if low + offset < 1 or high + offset > TOP:
            raise ValueError(f"ids: semantic fills a box with category_id + params.category_offset ({offset}), "
                             f"which must lie in 1..{TOP}: 0 is background and the array is uint16. The category "
                             f"ids run {low}..{high} ({{{used[0].listing()}}}), so the values would run "
                             f"{low + offset}..{high + offset}; category_offset: {1 - low} makes them "
                             f"{1}..{high - low + 1}")
    rows, values, starts = [], [], [0]
    for entry in found:
        # the image is centred on the plane, where the canvas readers put its pixels
        top, left = (grid[0] - entry.height) // 2, (grid[1] - entry.width) // 2
        for (r0, r1), (c0, c1), value in _boxes(entry, chosen[entry.coco] if chosen else None, form, semantic,
                                                offset):
            rows.append((r0 + top, r1 + top, c0 + left, c1 + left))
            values.append(value)
        starts.append(len(rows))
    return _Planes(grid, canvas is not None or len(found) > 1, np.array(rows, np.int64).reshape(-1, 4),
                   np.array(values, np.uint16), np.array(starts, np.int64))
