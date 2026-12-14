"""The run-length masks (RLE) of MS COCO JSON files as label planes, one annotated image per z plane. The urls are
the COCO files (one or several, each a plain url or a zip member) and `params.images` lists the annotated images,
the same urls and order as the raw array they label, so plane k of both is the k-th image.

No image is read. An image is found by its file name (the last step of its url) among the `images` entries of
all the COCO files; that entry gives the grid (`height`, `width`) and, through its `id`, the `annotations` whose
`segmentation` is `{"size": [height, width], "counts": ...}`: run lengths of zeros and ones in turn, zeros first,
down the columns of the image (column-major), as a list of numbers or as the string pycocotools packs them into.
Pixel (y, x) holds, for the mask covering it, the mask's 1-based number among the image's annotations (ids:
instance) or its COCO category id (ids: semantic), 0 where none does.

`open_array` stages and parses each COCO file once and decodes the run lengths of every bound image's masks to
check them; `read` decodes the masks of the plane it is asked for again and paints the columns of the region.
"""
import json
import re
from typing import Callable, NamedTuple

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
LISTS = ("images", "annotations")               # the lists a file must have; `categories` is read where it is
SHOWN = 5                                       # names an error message quotes
DIGITS = 7                                      # the most characters of one number of a packed string: 35 bits
_GAP = re.compile(r"[ \t\n\r]*")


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


def _numbers(text: str, what: str) -> np.ndarray:
    """The run lengths a packed COCO run-length string holds, as pycocotools unpacks it (rleFrString): a number is
    a row of characters of 5 bits each, lowest first, bit 5 saying that another follows and bit 4 of the last one
    being the sign; from the fourth number on a number is the difference to the one two before it."""
    try:
        c = np.frombuffer(text.encode("ascii"), np.uint8).astype(np.int64) - 48
    except UnicodeEncodeError:
        c = np.array([-1])
    if not len(c):
        return np.zeros(0, np.int64)
    if ((c < 0) | (c > 63)).any():
        bad = next(ch for ch in text if not 48 <= ord(ch) < 112)
        raise ValueError(f"{what}: character {bad!r} is not one of a packed COCO run-length string")
    last = np.flatnonzero((c & 0x20) == 0)              # where each number's last character is
    if not len(last) or last[-1] != len(c) - 1:
        raise ValueError(f"{what}: the packed run-length string ends inside a number")
    first = np.append(0, last[:-1] + 1)
    if int((last - first).max()) >= DIGITS:
        raise ValueError(f"{what}: a number of more than {DIGITS} characters in the packed run-length string, "
                         "which is more than a 32 bit run length takes")
    place = np.arange(len(c)) - np.repeat(first, last - first + 1)      # each character's place in its number
    d = np.add.reduceat((c & 0x1F) << (5 * place), first)
    d |= np.where((c[last] & 0x10) != 0, np.left_shift(-1, 5 * (place[last] + 1)), 0)
    d[1::2] = np.cumsum(d[1::2])        # number i is its difference plus number i - 2, for i > 2: the odd ones
    d[2::2] = np.cumsum(d[2::2])        # add up from number 1, the even ones from number 2
    return d


def _runs(counts: "str | np.ndarray", size: int, what: str) -> tuple[np.ndarray, np.ndarray]:
    """(starts, ends) of the runs of ones, as positions in the column-major mask of `size` pixels. The lengths are
    of zeros and ones in turn, zeros first, and must fill the mask."""
    c = _numbers(counts, what) if isinstance(counts, str) else counts
    if (c < 0).any():
        raise ValueError(f"{what}: a run length below 0 ({int(c.min())})")
    if int(c.sum()) != size:
        raise ValueError(f"{what}: run lengths that add up to {int(c.sum())}, not to the mask's {size} pixels")
    edges = np.cumsum(c)
    return edges[0::2][:len(c) // 2], edges[1::2]


class _Entry(NamedTuple):
    """One element of a COCO file's `images`."""
    coco: "_Coco"
    file_name: str
    id: object
    height: object
    width: object


class _Annotation(NamedTuple):
    """One element of a COCO file's `annotations`: its run lengths as the file gives them (the packed string, or
    the list as an array), or what is wrong with its segmentation."""
    category: object
    number: object                          # its `id`, for messages
    crowd: object
    size: object                            # segmentation.size, as given
    counts: "str | np.ndarray | None"
    fault: str | None


class _Mask(NamedTuple):
    """One mask of a plane, checked: what it is painted with, its run lengths, and the columns [first, stop) that
    hold its pixels."""
    value: int
    counts: "str | np.ndarray"
    first: int
    stop: int


class _Coco:
    """One parsed COCO file: its categories, its `images` entries in file order, and its annotations by image id."""

    def __init__(self, text: str, url: str):
        self.url = url
        self.categories: dict[int, str] = {}
        self.entries: list[_Entry] = []
        self._ids: dict[object, _Entry] = {}
        self._clashes: set[object] = set()              # image ids that entries of different file names share
        self._annotations: dict[object, list[_Annotation]] = {}
        self._chosen: dict[tuple[str, ...] | None, set[int]] = {}
        listed = _walk(text, url, {"images": self._image, "annotations": self._annotation,
                                   "categories": self._category})
        if not set(LISTS) <= listed:
            raise ValueError(f"{url}: not a COCO file: it needs the lists `images` and `annotations`, and has "
                             f"{sorted(listed) or 'neither'}")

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
        seg, size, counts, fault = a.get("segmentation"), None, None, None
        if isinstance(seg, dict) and isinstance(seg.get("counts"), str):
            size, counts = seg.get("size"), seg["counts"]
        elif isinstance(seg, dict) and isinstance(seg.get("counts"), list):
            size = seg.get("size")
            try:
                if not all(type(c) is int for c in seg["counts"]):
                    raise OverflowError
                counts = np.array(seg["counts"], np.int64)
            except OverflowError:           # also what numpy raises for a number too large for it
                fault = f"run lengths that are not whole numbers a mask can have ({str(seg['counts'])[:80]})"
        elif isinstance(seg, list):
            fault = "the segmentation is polygon rings, not a run-length mask (RLE); this snippet reads " \
                    "run-length masks only"
        else:
            fault = f"no run-length mask (`size` and `counts`) in `segmentation` ({str(seg)[:80]})"
        image = a.get("image_id")
        self._annotations.setdefault(image if type(image) in (int, str) else None, []).append(
            _Annotation(a.get("category_id"), a.get("id"), a.get("iscrowd"), size, counts, fault))

    def annotated(self, entry: _Entry) -> int:
        return len(self._annotations.get(entry.id, ()))

    def offers(self) -> str:
        """What the file holds, for the errors a param is chosen from."""
        sizes: dict[tuple, int] = {}
        for e in self.entries:
            sizes[(e.height, e.width)] = sizes.get((e.height, e.width), 0) + 1
        return (f"{len(self.entries)} `images` entries, e.g. {[e.file_name for e in self.entries[:SHOWN]]}, "
                f"with (height, width): number of images = {sizes}, "
                f"{sum(map(len, self._annotations.values()))} annotations on "
                f"{sum(1 for e in self.entries if self.annotated(e))} of them, and the categories "
                f"{sorted(self.categories.items())}")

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

    def plane(self, entry: _Entry, names: list[str] | None, ids: str) -> list[_Mask]:
        """The masks of every annotation of a chosen category of the image `entry` lists, checked, in the order
        they are painted: where masks overlap, the one covering fewer pixels is on top, of equals the later in
        the file."""
        where = f"{self.url}: {entry.file_name!r}"
        if entry.id in self._clashes:
            raise ValueError(f"{where}: its `images` entry shares the id {entry.id!r} with an entry of another "
                             "file name, so the file does not say whose the annotations with that image_id are")
        h, w = entry.height, entry.width
        chosen = self.chosen(names) if names is not None or ids == "semantic" else None
        masks: list[tuple[int, int, _Mask]] = []
        read = 0
        for a in self._annotations.get(entry.id, ()):
            what = f"{where}: annotation {a.number!r}"
            if chosen is not None:              # the categories matter only where a param asks for them
                if type(a.category) is not int or a.category not in self.categories:
                    raise ValueError(f"{what} has category_id {a.category!r}, which is none of the file's "
                                     f"categories {sorted(self.categories.items())}")
                if a.category not in chosen:
                    continue
            if a.fault is not None:
                raise ValueError(f"{what}: {a.fault}")
            if a.crowd and ids == "instance":
                raise ValueError(f"{what} has iscrowd {a.crowd!r}: one mask over a group of objects, which is "
                                 "not an instance; ids: semantic reads it as a region of its category")
            if a.size != [h, w]:
                raise ValueError(f"{what}: a run-length mask of size {a.size!r} (height, width) on an image "
                                 f"whose `images` entry states {[h, w]}")
            read += 1
            value = read if ids == "instance" else a.category
            if not 1 <= value <= 65535:
                raise ValueError(f"{where}: it needs the id {value} "
                                 f"({'its annotations numbered from 1' if ids == 'instance' else 'a category id'}"
                                 "), outside 1..65535: 0 is background and the array is uint16")
            starts, ends = _runs(a.counts, h * w, what)
            ones = np.flatnonzero(ends > starts)
            if len(ones):                       # a mask without a pixel keeps its number and paints nothing
                masks.append((-int((ends - starts).sum()), read, _Mask(
                    value, a.counts, int(starts[ones[0]]) // h, (int(ends[ones[-1]]) - 1) // h + 1)))
        return [m for _, _, m in sorted(masks, key=lambda t: t[:2])]


def _paint(masks: list[_Mask], grid: tuple[int, int], lo: int, hi: int) -> np.ndarray:
    """The columns [lo, hi) of a plane of `grid` (height, width) as (height, hi - lo): the masks painted in their
    order, each cut to those columns."""
    h, w = grid
    out = np.zeros((hi - lo) * h, np.uint16)        # column after column, as the runs go; turned at the end
    for m in masks:
        if m.stop <= lo or m.first >= hi:
            continue
        starts, ends = _runs(m.counts, h * w, "")
        starts = np.clip(starts, lo * h, hi * h) - lo * h
        ends = np.clip(ends, lo * h, hi * h) - lo * h
        ones = ends > starts
        out[_ranges(starts[ones], (ends - starts)[ones])] = m.value
    return np.ascontiguousarray(out.reshape(hi - lo, h).T)


def _axis(sel: "int | slice", n: int) -> tuple[int, int, "int | slice"]:
    """The stretch [lo, hi) of an axis of n that `sel` reads from, and `sel` as an index into that stretch."""
    if not isinstance(sel, slice):
        i = range(n)[sel]                       # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1]) + 1
    stop = r[-1] - lo + (1 if r.step > 0 else -1)
    return lo, hi, slice(r[0] - lo, stop if stop >= 0 else None, r.step)


class _Planes:
    """One image per z plane (no z axis when there is one image), uint16 ids on the images' grid."""

    def __init__(self, planes: list[list[_Mask]], grid: tuple[int, int]):
        self._planes, self._grid = planes, grid
        self._last: tuple[int, int, int, np.ndarray] | None = None      # plane, lo, hi and those columns painted
        self.axes = "zyx" if len(planes) > 1 else "yx"
        self.shape = ((len(planes),) if len(planes) > 1 else ()) + grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a mask's runs go down whole columns: a region costs its columns' height
        self.voxel_size_nm = None       # a COCO file states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._cut(0, y, x)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(range(len(self._planes))[z], y, x)         # IndexError when out of range, like numpy
        planes = [self._cut(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:                      # an empty z range, as numpy gives it
            return np.zeros((0,) + tuple(len(range(n)[s]) for s, n in zip((y, x), self._grid)
                                         if isinstance(s, slice)), self.dtype)
        return np.stack(planes)

    def _cut(self, k: int, y: "int | slice", x: "int | slice") -> np.ndarray:
        """The y, x part of plane k; only the columns x reads from are painted, and the last ones are kept."""
        lo, hi, within = _axis(x, self._grid[1])
        last = self._last
        if last is None or last[0] != k or not last[1] <= lo <= hi <= last[2]:
            self._last = last = (k, lo, hi, _paint(self._planes[k], self._grid, lo, hi))
        return np.array(last[3][:, lo - last[1]:hi - last[1]][y, within])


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
    images, names, ids = src.params.get("images"), src.params.get("categories"), src.params.get("ids", "instance")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if names is not None and not (isinstance(names, list) and names and len(set(names)) == len(names)
                                  and all(isinstance(n, str) and n for n in names)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {names!r}")
    files = _urls(list(src.urls), io, "the urls")
    cocos = [_Coco(_text(io, url), url) for url in files]           # one text at a time is held
    offers = "; ".join(f"{c.url} has {c.offers()}" for c in cocos)
    if not (isinstance(images, list) and images and all(isinstance(u, str) and u for u in images)):
        raise ValueError("params.images must list the urls (globs included) of the annotated images, as the raw "
                         f"array's binding names them, got {images!r}; the planes are those images, each found "
                         f"by its file name among the `images` entries of the urls: {offers}")
    urls = _urls(images, io, "params.images")
    if set(files) & set(urls):
        raise ValueError(f"{sorted(set(files) & set(urls))[0]} is both a url and one of params.images; the urls "
                         "are the COCO files and params.images the annotated images")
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
        found.append(entries[0] if entries else None)
    if missing:
        raise ValueError(f"{len(missing)} of the {len(urls)} images of params.images have no `images` entry of "
                         f"their file name, e.g. {missing[:SHOWN]}: {offers}")
    if several:
        shown = "; ".join(f"{name}: " + ", ".join(
            f"id {e.id!r} with {e.coco.annotated(e)} annotations in {e.coco.url.rpartition('/')[2]}" for e in es)
            for name, es in several[:SHOWN])
        raise ValueError(f"{len(several)} of the {len(urls)} images of params.images have more than one `images` "
                         f"entry of their file name ({shown}); one entry makes a plane, so give as urls only the "
                         "COCO file whose masks this array holds (files that annotate the same images, such as "
                         "variants of one annotation, are arrays of their own)")
    grids: dict[tuple, int] = {}
    for entry in found:
        grids[(entry.height, entry.width)] = grids.get((entry.height, entry.width), 0) + 1
    if len(grids) != 1 or not all(type(n) is int and n > 0 for n in next(iter(grids))):
        raise ValueError("the images of one array need one `height` and `width` in pixels; their `images` "
                         f"entries state (height, width): number of images = {grids}; bind the images of each "
                         "size as an array of their own")
    planes = [entry.coco.plane(entry, names, ids) for entry in found]
    if ids == "semantic":       # one value must mean one category in every plane
        meanings = {tuple(sorted((i, c.categories[i]) for i in c.chosen(names))) for c in {e.coco for e in found}}
        if len(meanings) != 1:
            raise ValueError(f"the COCO files give the categories different ids: {sorted(meanings)}; with ids: "
                             "semantic a value would mean different things in different planes")
    return _Planes(planes, next(iter(grids)))
