"""COCO segmentation JSON as instance label planes, for images whose urls do not say their COCO `file_name`: the
urls are the COCO files (one or several, each a plain url, a zip member or a glob of them) and `params.file_names`
names the planes by the `file_name` of their `images` entries, one per plane in the order of the raw array they
label.

As coco-file-name-polygons-i780, which it supersedes, with one difference: a name of `params.categories` stands
for every category that carries it. A COCO file may list one name under several ids (CucurPollen's
annotations/A23_PUM_LEI_CM10_BQ1_1_3.json: 1 and 4 are both `non_germinated_grain`, 2 and 3 both
`germinated_grain`), and the annotations of all of them are that one class; i780 raises there.

No image is read. A name is compared whole and as written with the `file_name`s of all the COCO files; the entry
gives the grid (`height`, `width`) and, through its `id`, the `annotations` whose `segmentation` is a list of
rings `[x0, y0, x1, y1, ...]` in pixels of the image. Pixel (y, x) holds, for the annotation enclosing its centre
(x + 0.5, y + 0.5), its 1-based number among the image's read annotations, 0 where none does. A category id is
only looked up among the file's categories and never painted, so it may be any integer.

A COCO file is staged once (`io.fetch`) and parsed once, element by element, into flat arrays of coordinates:
`open_array` does that and checks every named image's annotations; `read` only draws.
"""
import json
import re
from array import array
from typing import Callable, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

REPEATED = ("first", "last")
LISTS = ("images", "annotations", "categories")
SHOWN = 5                                       # examples an error message quotes
OFFERED = 100                                   # file names an error message lists
_GAP = re.compile(r"[ \t\n\r]*")
_NUMBERS = {int, float}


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
        page = " It starts like a web page: the server sent a page in place of the file (Google Drive does for " \
               "a file it will not hand over without a confirmation, or over its download quota)." \
            if text.lstrip()[:1] == "<" else ""
        raise ValueError(f"{url}: not JSON: {e}; the file starts {text[:60]!r}.{page}") from None
    return listed


class _Entry(NamedTuple):
    """One element of a COCO file's `images`."""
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
                or self.categories.get(c["id"], c["name"]) != c["name"]:     # one id under two names
            raise ValueError(f"{self.url}: a category needs an integer `id` with one `name`, got {str(c)[:120]}"
                             f" among {sorted(self.categories.items())[:OFFERED]}")
        self.categories[c["id"]] = c["name"]

    def _image(self, im: object) -> None:
        if not (isinstance(im, dict) and isinstance(im.get("file_name"), str) and im["file_name"]):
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

    def chosen(self, names: list[str] | None) -> set[int]:
        """The ids of the categories named (all of them without names). A name stands for every category of the
        file that carries it: several ids where the file lists the name more than once, none where it does not
        list it, and then the file has no annotation of that class."""
        key = None if names is None else tuple(names)
        if key not in self._chosen:
            self._chosen[key] = {i for i, n in self.categories.items() if names is None or n in names}
        return self._chosen[key]

    def plane(self, entry: _Entry, names: list[str] | None) -> _Plane:
        """The polygons of every annotation of a chosen category of the image `entry` lists, checked."""
        where = f"{self.url}: {entry.file_name!r}"
        if entry.id in self._clashes:
            raise ValueError(f"{where}: its `images` entry shares the id {entry.id!r} with an entry of another "
                             "file name, so the file does not say whose the annotations with that image_id are")
        chosen, kept, firsts, counts = self.chosen(names), [], [], []
        for category, number, first, count in self._annotations.get(entry.id, ()):
            if type(category) is not int or category not in self.categories:
                raise ValueError(f"{where}: annotation {number!r} has category_id {category!r}, which is none of "
                                 f"the file's categories {sorted(self.categories.items())}")
            if category not in chosen:
                continue
            if count == 0:
                raise ValueError(f"{where}: annotation {number!r}: {first}")
            kept.append(number)
            firsts.append(first)
            counts.append(count)
        if len(kept) > 65535:
            raise ValueError(f"{where}: it has {len(kept)} annotations, which numbered from 1 pass 65535: 0 is "
                             "background and the array is uint16")
        counts = np.array(counts, np.int64)
        rings = _ranges(np.array(firsts, np.int64), counts)             # the rings of the plane, in the file
        ends = np.frombuffer(self._ends, np.int64)[rings] if len(rings) else rings
        starts = np.where(rings > 0, np.frombuffer(self._ends, np.int64)[rings - 1], 0) if len(rings) else rings
        numbers = _ranges(starts, ends - starts)
        xy = np.frombuffer(self._numbers, np.float64)[numbers].reshape(-1, 2) if len(numbers) \
            else np.zeros((0, 2), np.float64)
        plane = _Plane(np.arange(1, len(kept) + 1, dtype=np.uint16), np.repeat(np.arange(len(counts)), counts),
                       (ends - starts) // 2, xy)
        if len(xy):     # per annotation: finite numbers, and not wholly outside the image it is said to be of
            points = np.add.reduceat(plane.size, np.cumsum(counts) - counts)
            at = np.cumsum(points) - points             # where each annotation's points begin in xy
            low, high = np.minimum.reduceat(xy, at), np.maximum.reduceat(xy, at)
            size = (entry.width, entry.height)
            finite = np.isfinite(low) & np.isfinite(high)
            off = ~finite.all(axis=1) | (high < 0).any(axis=1) | (low > size).any(axis=1)
            if off.any():
                k = int(np.argmax(off))
                raise ValueError(f"{where}: annotation {kept[k]!r} spans x {low[k, 0]:g}..{high[k, 0]:g}, y "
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
    # the rings of one annotation are filled together: on a row's centre line the crossings of all of them, in
    # the order of `left`, bound the runs of pixels inside it in pairs (the first and second, the third and
    # fourth, ...), so a ring inside another of the same annotation is a hole and one beside it a second part
    key = np.sort((plane.ann[ring] * ny + row) * (nx + 1) + left)
    start, run = key[0::2], key[1::2] - key[0::2]
    line = start // (nx + 1)                            # annotation * ny + row
    inside = np.repeat(line // ny, run) * (ny * nx) + _ranges(line % ny * nx + start % (nx + 1), run)
    if not len(inside):                                 # (annotation, pixel), each once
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


def _text(io: IO, url: str) -> str:
    try:
        return io.fetch(url).read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url}: not UTF-8 text, so not a COCO JSON file (is it an image? the urls are the COCO "
                         f"files, and the images are named by params.file_names): {e}") from None


def _stem(name: str) -> str:
    """The last path step of a file name without its extension, in lower case: what a COCO `file_name` and the
    name of the image it means share when the file was exported under another extension or from another folder."""
    step = name.split("/")[-1].lower()
    return step.rpartition(".")[0] or step


def _offered(cocos: list[_Coco]) -> str:
    """The file names the COCO files hold, as an error message gives them to choose from."""
    names = [e.file_name for c in cocos for e in c.entries]
    more = f", ... and {len(names) - OFFERED} more" if len(names) > OFFERED else ""
    return f"the files hold {len(names)} `file_name`s: {names[:OFFERED]}{more}"


def open_array(src: Source, io: IO) -> Array:
    wanted, names, repeated = src.params.get("file_names"), src.params.get("categories"), src.params.get("repeated")
    if repeated is not None and repeated not in REPEATED:
        raise ValueError(f"params.repeated must be one of {REPEATED}, got {repeated!r}")
    if names is not None and not (isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)
                                  and len(set(names)) == len(names)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {names!r}")
    files = [u for url in src.urls for u in io.expand(url)]
    if not files:
        raise ValueError("the urls match no file")
    if len(set(files)) != len(files):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    cocos = [_Coco(_text(io, url), url) for url in files]           # one text at a time is held
    if not (isinstance(wanted, list) and wanted and all(isinstance(n, str) and n for n in wanted)):
        raise ValueError("params.file_names must list the `file_name` of each plane's image as the COCO files "
                         f"give it, in the order of the raw array's images, got {wanted!r}; {_offered(cocos)}")
    twice = sorted({n for n in wanted if wanted.count(n) > 1}) if len(set(wanted)) != len(wanted) else []
    if twice:
        raise ValueError(f"params.file_names names {twice[:SHOWN]} more than once; one name makes one plane")
    listed: dict[str, list[_Entry]] = {}
    for coco in cocos:
        for entry in coco.entries:
            listed.setdefault(entry.file_name, []).append(entry)
    missing = [n for n in wanted if n not in listed]
    if missing:
        stems: dict[str, list[str]] = {}
        for name in listed:
            stems.setdefault(_stem(name), []).append(name)
        near = {n: stems[_stem(n)] for n in missing[:SHOWN] if _stem(n) in stems}
        hint = f" Entries with the same last path step, its extension apart: {near}." if near else ""
        raise ValueError(f"{len(missing)} of the {len(wanted)} names of params.file_names are not the `file_name` "
                         f"of an `images` entry in the {len(files)} COCO files ({files[0]}"
                         f"{', ...' if len(files) > 1 else ''}): {missing[:SHOWN]}; {_offered(cocos)}. A name is "
                         f"compared whole and as written, folders included.{hint}")
    several = [(n, listed[n]) for n in wanted if len(listed[n]) > 1]
    if several and repeated is None:
        shown = "; ".join(f"{name!r}: " + ", ".join(
            f"id {e.id!r} with {e.coco.annotated(e)} annotations in {e.coco.url.rpartition('/')[2]}" for e in es)
            for name, es in several[:SHOWN])
        raise ValueError(f"{len(several)} of the {len(wanted)} names of params.file_names have more than one "
                         f"`images` entry ({shown}); one entry makes a plane: params.repeated 'first' or 'last' "
                         "takes the first or last of them in the order of the urls, then of each file's `images`")
    found = [listed[n][-1 if repeated == "last" else 0] for n in wanted]
    grids: dict[tuple, int] = {}
    for entry in found:
        grids[(entry.height, entry.width)] = grids.get((entry.height, entry.width), 0) + 1
    if len(grids) != 1 or not all(type(n) is int and n > 0 for n in next(iter(grids))):
        raise ValueError("the images of one array need one `height` and `width` in pixels; their `images` "
                         f"entries state (height, width): number of images = {grids}; bind the images of each "
                         "size as an array of their own")
    if names is not None:       # a name is a class of the array when one of its planes' files lists it
        files_of: dict[str, int] = {}
        for coco in {id(e.coco): e.coco for e in found}.values():
            for name in sorted(set(coco.categories.values())):
                files_of[name] = files_of.get(name, 0) + 1
        files_of = dict(sorted(files_of.items()))
        absent = [n for n in names if n not in files_of]
        if absent:
            raise ValueError(f"params.categories names {absent}, which is the name of no category in the "
                             f"{len({id(e.coco) for e in found})} COCO files the planes come from; their "
                             f"categories are (name: number of those files that list it) {files_of}. A name is "
                             "compared whole and as written.")
    return _Planes([entry.coco.plane(entry, names) for entry in found], next(iter(grids)))
