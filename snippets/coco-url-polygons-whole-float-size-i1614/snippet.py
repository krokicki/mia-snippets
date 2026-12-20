"""COCO segmentation JSON as label planes, for COCO files that are not beside their images: the urls are the COCO
files (one or several, each a plain url or a zip member) and `params.images` lists the annotated images, the same
urls and order as the raw array they label, so plane k of both is the k-th image.

No image is read. An image is found by its file name (the last step of its url) among the `images` entries of
all the COCO files; that entry gives the grid (`height`, `width`) and, through its `id`, the `annotations` whose
`segmentation` is a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image. Pixel (y, x) holds, for the
annotation enclosing its centre (x + 0.5, y + 0.5), its 1-based number among the image's annotations (ids:
instance), its COCO category id (ids: semantic) or the 1-based place of its category's name in
`params.categories` (ids: class, for files whose category ids start at 0), 0 where none does.

A `height` or `width` is a whole number of pixels, written as a JSON integer or as a float without a fraction
(`512.0`, as exporters that compute the size write it); one with a fraction is not a pixel size and raises.

A COCO file of hundreds of MB is staged once (`io.fetch`) and parsed once, element by element, into flat arrays
of coordinates: `open_array` does that and checks every bound image's annotations; `read` only draws.
"""
import json
import re
from array import array
from typing import Callable, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic", "class")
REPEATED = ("first", "last")
LISTS = ("images", "annotations", "categories")
SHOWN = 5                                       # names an error message quotes
_GAP = re.compile(r"[ \t\n\r]*")
_NUMBERS = {int, float}


def _pixels(n: object) -> object:
    """A stated height or width as a number of pixels: an integer above 0 as it is, a float of a whole-number
    value above 0 (512.0) as that integer. Anything else (a fraction, 0, a string, true, null, nothing) is
    returned as stated, a list or an object as the start of its text: it is no pixel size, and the error that
    refuses it shows it."""
    if type(n) is float and n.is_integer() and n > 0:       # inf and nan are no whole numbers
        return int(n)
    return str(n)[:40] if isinstance(n, (list, dict)) else n


def _steps(url: str) -> list[str]:
    """The path steps of a file url: of the member for `<zip url>::<member>`, of the url's path otherwise."""
    _, sep, member = url.rpartition("::")
    return (member if sep else url.partition("://")[2].partition("/")[2]).split("/")


def _ranges(starts: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """starts[0], starts[0] + 1, ... (counts[0] numbers), then the same from every further start."""
    ends = np.cumsum(counts, dtype=np.int64)
    return np.arange(ends[-1] if len(ends) else 0, dtype=np.int64) + np.repeat(starts - (ends - counts), counts)


def _walk(text: str, url: str, sinks: dict[str, Callable[[object], None]]) -> set[str]:
    """Parse the JSON object `text` holds, member by member and each list among them element by element, so no
    more than one element is held as Python objects. An element of the list under a key of `sinks` goes to that
    sink; every other value is parsed and dropped. Returns the keys of `sinks` whose value was a list."""
    decode, gap, listed = json.JSONDecoder().raw_decode, _GAP.match, set()

    def mark(i: int, marks: str) -> tuple[str, int]:
        """The one of `marks` at i, and the index of what follows it; white space is passed over."""
        i = gap(text, i).end()
        if text[i:i + 1] not in tuple(marks):
            raise json.JSONDecodeError(f"Expecting one of {' '.join(marks)}", text, i)
        return text[i], gap(text, i + 1).end()

    try:
        _, i = mark(0, "{")
        more = text[i:i + 1] != "}"
        while more:
            key, i = decode(text, i)
            if not isinstance(key, str):
                raise json.JSONDecodeError("Expecting a member name", text, i)
            _, i = mark(i, ":")
            if text[i:i + 1] != "[":
                _, i = decode(text, i)
            else:
                sink = sinks.get(key)
                if sink is not None:
                    listed.add(key)
                _, i = mark(i, "[")
                items = text[i:i + 1] != "]"
                while items:
                    item, i = decode(text, i)
                    if sink is not None:
                        sink(item)
                    found, behind = mark(i, ",]")
                    items, i = found == ",", behind if found == "," else i
                _, i = mark(i, "]")
            found, behind = mark(i, ",}")
            more, i = found == ",", behind if found == "," else i
        _, i = mark(i, "}")
        if i != len(text):
            raise json.JSONDecodeError("Text after the JSON object", text, i)
    except json.JSONDecodeError as e:
        raise ValueError(f"{url}: not JSON: {e}") from None
    return listed


class _Entry(NamedTuple):
    """One element of a COCO file's `images`. `height` and `width` are integers where the file states a whole
    number of pixels, as an integer or as a float (`_pixels`), and what it states otherwise."""
    coco: "_Coco"
    file_name: str
    id: object
    height: object
    width: object


class _Plane(NamedTuple):
    """The polygons of one image: `xy` holds the points of all rings one after another, ring r has `size[r]` of
    them and belongs to annotation `ann[r]` (numbered from 0 in file order), which is painted `values[ann[r]]`."""
    values: np.ndarray      # (A,) uint16
    ann: np.ndarray         # (R,) int64
    size: np.ndarray        # (R,) int64
    xy: np.ndarray          # (N, 2) float64: x, y


class _Coco:
    """One parsed COCO file: its categories, its `images` entries in file order, and its annotations by image id
    with their rings in two flat arrays."""

    def __init__(self, text: str, url: str):
        self.url = url
        self.categories: dict[int, str] = {}
        self.entries: list[_Entry] = []
        self._ids: dict[object, _Entry] = {}
        self._clashes: set[object] = set()              # image ids that entries of different file names share
        # image id -> (category_id, id, first ring, rings), or (category_id, id, what is wrong with it, 0)
        self._annotations: dict[object, list[tuple]] = {}
        self._numbers = array("d")                      # every ring's x0, y0, x1, y1, ... one after another
        self._ends = array("q")                         # per ring: where its numbers end in `_numbers`
        self._chosen: dict[tuple[str, ...] | None, set[int]] = {}
        listed = _walk(text, url, {"images": self._image, "annotations": self._annotation,
                                   "categories": self._category})
        if listed != set(LISTS):
            raise ValueError(f"{url}: not a COCO file: it needs the lists `images`, `annotations` and "
                             f"`categories`, and has {sorted(listed) or 'none of them'}")

    def _category(self, c: object) -> None:
        if not (isinstance(c, dict) and type(c.get("id")) is int and isinstance(c.get("name"), str)) \
                or c["id"] in self.categories:
            raise ValueError(f"{self.url}: a category needs an integer `id` of its own and a `name`, got "
                             f"{str(c)[:120]}")
        self.categories[c["id"]] = c["name"]

    def _image(self, im: object) -> None:
        if not (isinstance(im, dict) and isinstance(im.get("file_name"), str) and im["file_name"].split("/")[-1]):
            raise ValueError(f"{self.url}: an `images` entry has no `file_name`: {str(im)[:120]}")
        if type(im.get("id")) not in (int, str):
            raise ValueError(f"{self.url}: an `images` entry has no integer or string `id`: {str(im)[:120]}")
        entry = _Entry(self, im["file_name"], im["id"], _pixels(im.get("height")), _pixels(im.get("width")))
        known = self._ids.setdefault(entry.id, entry)
        if known is entry:
            self.entries.append(entry)
        elif known[1:] != entry[1:]:        # the same entry listed twice is one entry; this is another image
            self._clashes.add(entry.id)

    def _annotation(self, a: object) -> None:
        if not isinstance(a, dict):
            raise ValueError(f"{self.url}: an element of `annotations` is not an object: {str(a)[:120]}")
        seg, first, fault = a.get("segmentation"), len(self._ends), None
        if isinstance(seg, dict):
            fault = "the segmentation is a run-length mask (RLE), not polygons; this snippet reads polygon " \
                    "segmentations only"
        elif not isinstance(seg, list) or not seg:
            fault = f"no polygon in `segmentation` ({str(seg)[:80]}); a box-only annotation is not a " \
                    "segmentation and this snippet does not fill boxes"
        else:
            for ring in seg:
                good = isinstance(ring, list) and len(ring) >= 6 and len(ring) % 2 == 0 \
                    and set(map(type, ring)) <= _NUMBERS
                try:
                    if good:
                        self._numbers.extend(ring)
                except OverflowError:       # an integer too large for a float
                    good = False
                if not good:
                    fault = "a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more points of " \
                            f"numbers, got {str(ring)[:80]}"
                    del self._numbers[self._ends[first - 1] if first else 0:]
                    del self._ends[first:]
                    break
                self._ends.append(len(self._numbers))
        image = a.get("image_id")
        self._annotations.setdefault(image if type(image) in (int, str) else None, []).append(
            (a.get("category_id"), a.get("id"), first, len(self._ends) - first) if fault is None
            else (a.get("category_id"), a.get("id"), fault, 0))

    def annotated(self, entry: _Entry) -> int:
        return len(self._annotations.get(entry.id, ()))

    def chosen(self, names: list[str] | None) -> set[int]:
        """The ids of the categories named (all of them without names); a name must be exactly one category's."""
        key = None if names is None else tuple(names)
        if key not in self._chosen:
            ids = set(self.categories) if names is None else set()
            for name in names or []:
                found = [i for i, n in self.categories.items() if n == name]
                if len(found) != 1:
                    raise ValueError(f"{self.url}: params.categories names {name!r}, which is the name of "
                                     f"{len(found)} categories; the file has {sorted(self.categories.items())}")
                ids.add(found[0])
            self._chosen[key] = ids
        return self._chosen[key]

    def plane(self, entry: _Entry, names: list[str] | None, ids: str) -> _Plane:
        """The polygons of every annotation of a chosen category of the image `entry` lists, checked."""
        where = f"{self.url}: {entry.file_name!r}"
        if entry.id in self._clashes:
            raise ValueError(f"{where}: its `images` entry shares the id {entry.id!r} with an entry of another "
                             "file name, so the file does not say whose the annotations with that image_id are")
        chosen, values, firsts, counts = self.chosen(names), [], [], []
        for category, number, first, count in self._annotations.get(entry.id, ()):
            if type(category) is not int or category not in self.categories:
                raise ValueError(f"{where}: annotation {number!r} has category_id {category!r}, which is none of "
                                 f"the file's categories {sorted(self.categories.items())}")
            if category not in chosen:
                continue
            if count == 0:
                raise ValueError(f"{where}: annotation {number!r}: {first}")
            values.append(len(values) + 1 if ids == "instance" else category if ids == "semantic"
                          else names.index(self.categories[category]) + 1)
            firsts.append(first)
            counts.append(count)
        if values and not (min(values) >= 1 and max(values) <= 65535):
            if ids != "semantic":
                raise ValueError(f"{where}: it needs the ids {min(values)}..{max(values)} (its annotations "
                                 "numbered from 1), outside 1..65535: 0 is background and the array is uint16")
            off = sorted((i, self.categories[i]) for i in set(values) if not 1 <= i <= 65535)
            raise ValueError(f"{where}: ids: semantic paints an annotation's COCO category_id, and its "
                             f"annotations have the categories {off}, whose ids are outside 1..65535: 0 is "
                             "background and the array is uint16, so such a class cannot be told from "
                             f"background. The file's categories are {sorted(self.categories.items())}: with "
                             "ids: class and params.categories listing their names, a pixel holds the 1-based "
                             "place of its category's name in that list; or bind one array per category "
                             "(params.categories with one name) with ids: instance")
        counts = np.array(counts, np.int64)
        rings = _ranges(np.array(firsts, np.int64), counts)             # the rings of the plane, in the file
        ends = np.frombuffer(self._ends, np.int64)[rings] if len(rings) else rings
        starts = np.where(rings > 0, np.frombuffer(self._ends, np.int64)[rings - 1], 0) if len(rings) else rings
        numbers = _ranges(starts, ends - starts)
        xy = np.frombuffer(self._numbers, np.float64)[numbers].reshape(-1, 2) if len(numbers) \
            else np.zeros((0, 2), np.float64)
        plane = _Plane(np.array(values, np.uint16), np.repeat(np.arange(len(counts)), counts), (ends - starts) // 2, xy)
        if len(xy):     # per annotation: finite numbers, and not wholly outside the image it is said to be of
            points = np.add.reduceat(plane.size, np.cumsum(counts) - counts)
            at = np.cumsum(points) - points             # where each annotation's points begin in xy
            low, high = np.minimum.reduceat(xy, at), np.maximum.reduceat(xy, at)
            size = (entry.width, entry.height)
            finite = np.isfinite(low) & np.isfinite(high)
            off = ~finite.all(axis=1) | (high < 0).any(axis=1) | (low > size).any(axis=1)
            if off.any():
                k = int(np.argmax(off))
                number = [a[1] for a in self._annotations[entry.id] if a[0] in chosen][k]
                raise ValueError(f"{where}: annotation {number!r} spans x {low[k, 0]:g}..{high[k, 0]:g}, y "
                                 f"{low[k, 1]:g}..{high[k, 1]:g}, not finite or wholly outside the "
                                 f"{entry.width}x{entry.height} image the file states; is this the image the "
                                 "polygons were drawn on?")
        return plane


def _paint(plane: _Plane, grid: tuple[int, int]) -> np.ndarray:
    """The plane's annotations painted with their values on a (Y, X) grid, 0 elsewhere. A pixel is inside an
    annotation when its centre is inside one of the annotation's rings, each closed and filled by the even-odd
    rule. Where annotations overlap, the one covering fewer pixels is on top, of equals the later in the file."""
    ny, nx = grid
    out = np.zeros(grid, np.uint16)
    x, y = plane.xy[:, 0], plane.xy[:, 1]
    ends = np.cumsum(plane.size)
    after = np.arange(1, len(x) + 1)
    after[ends - 1] = ends - plane.size                 # each point's successor: a ring's last point closes it
    xb, yb = x[after], y[after]
    # an edge spans the rows whose centre lies in [min(ya, yb), max(ya, yb)); those outside the grid are left out
    row0 = np.clip(np.ceil(np.minimum(y, yb) - 0.5), 0, ny).astype(np.int64)
    row1 = np.clip(np.ceil(np.maximum(y, yb) - 0.5), 0, ny).astype(np.int64)
    rows = np.maximum(row1 - row0, 0)
    edge = np.repeat(np.arange(len(x)), rows)           # one (edge, row) pair for every such crossing
    row = _ranges(row0, rows)
    cross = x[edge] + (xb[edge] - x[edge]) * (row + 0.5 - y[edge]) / (yb[edge] - y[edge])
    left = np.searchsorted(np.arange(nx) + 0.5, cross)  # the pixel centres of the row left of the crossing
    ring = np.repeat(np.arange(len(plane.size)), plane.size)[edge]
    # a closed ring crosses a row's centre line an even number of times: in the order of `left`, the first and
    # second crossing, the third and fourth, ... bound the runs of pixels inside the ring
    key = np.sort((ring * ny + row) * (nx + 1) + left)
    start, run = key[0::2], key[1::2] - key[0::2]
    line = start // (nx + 1)                            # ring * ny + row
    pixel = _ranges(line % ny * nx + start % (nx + 1), run)
    inside = np.unique(np.repeat(plane.ann[line // ny], run) * (ny * nx) + pixel)   # (annotation, pixel), once
    if not len(inside):
        return out
    ann, pixel = inside // (ny * nx), inside % (ny * nx)
    order = np.argsort(-np.bincount(ann, minlength=len(plane.values)), kind="stable")    # as they are painted
    rank = np.empty(len(order), np.int64)
    rank[order] = np.arange(len(order))
    top = np.sort(pixel * len(order) + rank[ann])       # per pixel, the annotation painted last comes last
    top = top[np.append(top[1:] // len(order) != top[:-1] // len(order), True)]
    out.reshape(-1)[top // len(order)] = plane.values[order[top % len(order)]]
    return out


class _Planes:
    """One image per z plane (no z axis when there is one image), uint16 ids on the images' grid."""

    def __init__(self, planes: list[_Plane], grid: tuple[int, int]):
        self._planes, self._grid = planes, grid
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "zyx" if len(planes) > 1 else "yx"
        self.shape = ((len(planes),) if len(planes) > 1 else ()) + grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs the drawing of its whole image
        self.voxel_size_nm = None       # a COCO file states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[inner]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._planes))[z]]
        if not planes:
            return np.zeros((0,) + np.zeros(self._grid, bool)[inner].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, _paint(self._planes[k], self._grid))
        return self._last[1]


def _urls(given: list[str], io: IO, what: str) -> list[str]:
    urls = [u for url in given for u in io.expand(url)]
    if not urls:
        raise ValueError(f"{what} match no file")
    if len(set(urls)) != len(urls):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return urls


def _text(io: IO, url: str) -> str:
    try:
        return io.fetch(url).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not UTF-8 text, so not a COCO JSON file: {e}") from None


def open_array(src: Source, io: IO) -> Array:
    images, names = src.params.get("images"), src.params.get("categories")
    ids, repeated = src.params.get("ids", "instance"), src.params.get("repeated")
    if not (isinstance(images, list) and images and all(isinstance(u, str) and u for u in images)):
        raise ValueError("params.images must list the urls (globs included) of the annotated images, as the raw "
                         f"array's binding lists them, got {images!r}")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if repeated is not None and repeated not in REPEATED:
        raise ValueError(f"params.repeated must be one of {REPEATED}, got {repeated!r}")
    if names is not None and not (isinstance(names, list) and names and len(set(names)) == len(names)
                                  and all(isinstance(n, str) and n for n in names)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {names!r}")
    files = _urls(list(src.urls), io, "the urls")
    urls = _urls(images, io, "params.images")
    if set(files) & set(urls):
        raise ValueError(f"{sorted(set(files) & set(urls))[0]} is both a url and one of params.images; the urls "
                         "are the COCO files and params.images the annotated images")
    cocos = [_Coco(_text(io, url), url) for url in files]           # one text at a time is held
    if ids == "class" and names is None:
        offered = sorted({name for c in cocos for name in c.categories.values()})
        raise ValueError("params.ids 'class' needs params.categories: a pixel then holds the 1-based place of "
                         "its annotation's category name in that list (the first name 1, the second 2), whatever "
                         f"ids the COCO files give the categories; the files' category names are {offered}, and "
                         f"their (id, name) lists {[sorted(c.categories.items()) for c in cocos][:SHOWN]}")
    listed: dict[str, list[_Entry]] = {}
    for coco in cocos:
        for entry in coco.entries:
            listed.setdefault(entry.file_name.split("/")[-1], []).append(entry)
    total = sum(len(c.entries) for c in cocos)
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
        found.append(entries[-1 if repeated == "last" else 0] if entries else None)
    if missing:
        raise ValueError(f"{len(missing)} of the {len(urls)} images of params.images have no `images` entry of "
                         f"their file name in {files}, e.g. {missing[:SHOWN]}; the files list {total} images, "
                         f"e.g. {[e.file_name for c in cocos for e in c.entries[:SHOWN]][:2 * SHOWN]}")
    if several and repeated is None:
        shown = "; ".join(f"{name}: " + ", ".join(
            f"id {e.id!r} with {e.coco.annotated(e)} annotations in {e.coco.url.rpartition('/')[2]}" for e in es)
            for name, es in several[:SHOWN])
        raise ValueError(f"{len(several)} of the {len(urls)} images of params.images have more than one `images` "
                         f"entry of their file name ({shown}); one entry makes a plane: params.repeated 'first' "
                         "or 'last' takes the first or last of them in the order of the urls, then of each "
                         "file's `images`")
    grids: dict[tuple, int] = {}
    for entry in found:
        grids[(entry.height, entry.width)] = grids.get((entry.height, entry.width), 0) + 1
    if len(grids) != 1 or not all(type(n) is int and n > 0 for n in next(iter(grids))):
        raise ValueError("the images of one array need one `height` and `width`, each a whole number of pixels "
                         "above 0 (an integer, or a float without a fraction such as 512.0); their `images` "
                         f"entries state (height, width): number of images = {grids}; bind the images of each "
                         "size as an array of their own. A size that is absent or has a fraction is not one "
                         "this snippet can draw on: it reads no image, so the grid is the COCO file's word")
    planes = [entry.coco.plane(entry, names, ids) for entry in found]
    if ids == "semantic":       # one value must mean one category in every plane
        meanings = {tuple(sorted((i, c.categories[i]) for i in c.chosen(names))) for c in {e.coco for e in found}}
        if len(meanings) != 1:
            raise ValueError(f"the COCO files give the categories different ids: {sorted(meanings)}; with ids: "
                             "semantic a value would mean different things in different planes")
    return _Planes(planes, next(iter(grids)))
