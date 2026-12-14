"""COCO segmentation JSON as label planes, for COCO files that are not beside their images: the urls are the COCO
files (one or several, each a plain url or a zip member) and `params.images` lists the annotated images, the same
urls and order as the raw array they label, so plane k of both is the k-th image.

An image is found by its file name (the last step of its url) among the `images` entries of all the COCO files;
that entry gives, through its `id`, the `annotations` whose `segmentation` is a list of rings
`[x0, y0, x1, y1, ...]` in pixels of the image. Pixel (y, x) holds, for the annotation enclosing its centre
(x + 0.5, y + 0.5), its 1-based number among the image's annotations (ids: instance) or its COCO category id
(ids: semantic), 0 where none does.

The grid of a plane is the `height` and `width` its entry states. An entry that states none (0, null, absent:
an export that did not know the image's size) takes `params.shape`, [height, width], which the binding gives;
entries that do state a size must state that one, since an array has one grid. With such entries and no
`params.shape`, open raises and says what there is to choose from: the sizes the other entries state, the extent
of the unsized images' polygons, and the size in the own header (PNG, JPEG) of the first, middle and last of
them, the only images this snippet ever reads. With a complete binding no image is read.

A COCO file of hundreds of MB is staged once (`io.fetch`) and parsed once, element by element, into flat arrays
of coordinates: `open_array` does that and checks every bound image's annotations; `read` only draws.
"""
import json
import re
import struct
from array import array
from typing import Callable, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
REPEATED = ("first", "last")
LISTS = ("images", "annotations", "categories")
SHOWN = 5                                       # names an error message quotes
HEAD = 1 << 18                                  # bytes of an image looked at for the size its header states
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
JPEG_FRAMES = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}      # SOFn: the segment that states height and width
_GAP = re.compile(r"[ \t\n\r]*")
_NUMBERS = {int, float}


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
    """One element of a COCO file's `images`."""
    coco: "_Coco"
    file_name: str
    id: object
    height: object
    width: object

    @property
    def stated(self) -> tuple[int, int] | None:
        """(height, width) as the entry states them in pixels, None when it does not: 0, null, absent, no integer."""
        if all(type(n) is int and n > 0 for n in (self.height, self.width)):
            return self.height, self.width
        return None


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
        entry = _Entry(self, im["file_name"], im["id"], im.get("height"), im.get("width"))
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

    def extent(self, entry: _Entry) -> tuple[float, float, float, float] | None:
        """(x min, x max, y min, y max) over the polygons of all the image's annotations, None without any."""
        rings = [r for *_, first, count in self._annotations.get(entry.id, ()) if count    # 0: a faulty one
                 for r in range(first, first + count)]
        if not rings:
            return None
        numbers = np.frombuffer(self._numbers, np.float64)
        xy = np.concatenate([numbers[self._ends[r - 1] if r else 0:self._ends[r]] for r in rings]).reshape(-1, 2)
        return float(xy[:, 0].min()), float(xy[:, 0].max()), float(xy[:, 1].min()), float(xy[:, 1].max())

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

    def plane(self, entry: _Entry, names: list[str] | None, ids: str, grid: tuple[int, int]) -> _Plane:
        """The polygons of every annotation of a chosen category of the image `entry` lists, checked; `grid` is
        the (height, width) the image is drawn on, which the entry states or the binding gives."""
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
            values.append(len(values) + 1 if ids == "instance" else category)
            firsts.append(first)
            counts.append(count)
        if values and not (min(values) >= 1 and max(values) <= 65535):
            raise ValueError(f"{where}: it needs the ids {min(values)}..{max(values)} "
                             f"({'its annotations numbered from 1' if ids == 'instance' else 'COCO category ids'}"
                             "), outside 1..65535: 0 is background and the array is uint16")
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
            size = (grid[1], grid[0])
            finite = np.isfinite(low) & np.isfinite(high)
            off = ~finite.all(axis=1) | (high < 0).any(axis=1) | (low > size).any(axis=1)
            if off.any():
                k = int(np.argmax(off))
                number = [a[1] for a in self._annotations[entry.id] if a[0] in chosen][k]
                raise ValueError(f"{where}: annotation {number!r} spans x {low[k, 0]:g}..{high[k, 0]:g}, y "
                                 f"{low[k, 1]:g}..{high[k, 1]:g}, not finite or wholly outside the image of "
                                 f"width {grid[1]} and height {grid[0]} that "
                                 f"{'its entry states' if entry.stated else 'params.shape gives'}; is this the "
                                 "image the polygons were drawn on?")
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


def _header_size(io: IO, url: str) -> str:
    """What the image at `url` states of its size in its own header, in words for an error message. Its first
    HEAD bytes are looked at, by range where the file can be read so, else from the file staged whole (a deflated
    zip member)."""
    name = _steps(url)[-1]
    try:
        with io.open(url) as fh:
            head = fh.read(HEAD)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            head = fh.read(HEAD)
    if head[:8] == PNG and head[12:16] == b"IHDR" and len(head) >= 24:
        width, height = struct.unpack(">II", head[16:24])
        return f"{name} is a PNG of height {height}, width {width}"
    if head[:2] == JPEG:
        i = 2
        while i + 9 <= len(head) and head[i] == 0xFF:
            if head[i + 1] in JPEG_FRAMES:
                height, width = struct.unpack(">HH", head[i + 5:i + 9])
                return f"{name} is a JPEG of height {height}, width {width}"
            if head[i + 1] == 0xFF:                             # a fill byte before a marker
                i += 1
            elif head[i + 1] in (0x01, *range(0xD0, 0xD8)):     # markers without a segment
                i += 2
            else:
                i += 2 + struct.unpack(">H", head[i + 2:i + 4])[0]
        return f"{name} is a JPEG whose first {HEAD} bytes state no size"
    return f"{name} is neither a PNG nor a JPEG (it starts {head[:8]!r}), so its size was not read"


def _grid(found: list[_Entry], urls: list[str], shape: object, io: IO) -> tuple[int, int]:
    """The one (height, width) of all planes: what the entries state, and `shape` for those that state none."""
    stated: dict[tuple[int, int], int] = {}
    said: dict[tuple, int] = {}                 # what the entries without a size have in its place
    unsized = [k for k, entry in enumerate(found) if entry.stated is None]
    for entry in found:
        if entry.stated is None:    # a number, null or a string as it is, anything else (a list) as its text
            key = tuple(n if n is None or type(n) in (bool, int, float, str) else str(n)[:40]
                        for n in (entry.height, entry.width))
            said[key] = said.get(key, 0) + 1
        else:
            stated[entry.stated] = stated.get(entry.stated, 0) + 1
    counts = f"(height, width): number of images = {stated}"
    if len(stated) > 1:
        raise ValueError("the images of one array need one `height` and `width` in pixels; their `images` "
                         f"entries state {counts}" + (f", and {len(unsized)} state none" if unsized else "")
                         + "; bind the images of each size as an array of their own")
    if shape is not None:
        if not (isinstance(shape, list) and len(shape) == 2 and all(type(n) is int and n > 0 for n in shape)):
            raise ValueError(f"params.shape must be [height, width] in pixels, two positive integers, got {shape!r}")
        if stated and tuple(shape) not in stated:
            raise ValueError(f"params.shape is {shape}, but the `images` entries that state a size state {counts}; "
                             "an array has one grid, so params.shape is that size, or the images whose entry "
                             "states none are bound as an array of their own")
        return shape[0], shape[1]
    if not unsized:
        return next(iter(stated))
    # no grid for some planes: say what the files offer to choose params.shape from
    names = [found[k].file_name for k in unsized]
    spans = [s for s in (found[k].coco.extent(found[k]) for k in unsized) if s is not None]
    polygons = "none of them has a polygon" if not spans else \
        f"the polygons of {len(spans)} of them span x {min(s[0] for s in spans):g}..{max(s[1] for s in spans):g}, " \
        f"y {min(s[2] for s in spans):g}..{max(s[3] for s in spans):g} (a polygon may leave its image a little)"
    sample = sorted({unsized[0], unsized[len(unsized) // 2], unsized[-1]})
    headers = "; ".join(_header_size(io, urls[k]) for k in sample)
    raise ValueError(f"{len(unsized)} of the {len(found)} images of params.images have an `images` entry that "
                     f"states no `height` and `width` in pixels (in their place, (height, width): number of "
                     f"images = {said}), e.g. {names[:SHOWN]}, so the COCO files do not say what grid their "
                     "polygons are drawn on. Give it as params.shape [height, width]. What there is to choose "
                     f"from: the other entries state {counts if stated else 'no size either'}; {polygons}; the "
                     f"first, middle and last of them were opened, and by its own header {headers} (the others "
                     "were not read)")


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
    grid = _grid(found, urls, src.params.get("shape"), io)
    planes = [entry.coco.plane(entry, names, ids, grid) for entry in found]
    if ids == "semantic":       # one value must mean one category in every plane
        meanings = {tuple(sorted((i, c.categories[i]) for i in c.chosen(names))) for c in {e.coco for e in found}}
        if len(meanings) != 1:
            raise ValueError(f"the COCO files give the categories different ids: {sorted(meanings)}; with ids: "
                             "semantic a value would mean different things in different planes")
    return _Planes(planes, grid)
