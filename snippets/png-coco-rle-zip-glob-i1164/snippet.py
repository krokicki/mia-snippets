"""The run-length masks (RLE) one MS COCO JSON file holds for the images of a zip, the COCO file a member of the
same zip: a label array with one image per z plane.

The url is the zip. `params.glob` picks the images among its members, sorted by name, and `params.annotations`
names the COCO file. An image's masks are those of the `images` entry whose `file_name` ends the member's name
(`0022.png` for `coco_format/test/images/0022.png`), on the grid of the `height` and `width` that entry states,
which every image of the array must share. A mask is COCO's run-length encoding, `{size: [height, width], counts}`:
the lengths of the runs of 0 and 1 in turn, 0 first, down the columns of the image (column-major), as a list of
numbers or as the string pycocotools packs them into.

`open_array` lists the zip (`io.list`), fetches the COCO member whole (`io.fetch`, which checks its CRC) and decodes
the run lengths of every annotation of the images it binds. `read` paints the planes it is asked for. No image is
read.
"""
import json
from fnmatch import fnmatchcase

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
IDS_MAX = 65535     # the largest id a uint16 plane holds
DIGITS = 13         # characters of one number in a packed string at most, 5 bits each: more than an image has pixels
SHOWN = 40          # entries an error lists before it cuts the list

Grid = tuple[int, int]                                  # (height, width)
Mask = tuple[int, int, np.ndarray]                      # value, pixels covered, the places where the mask changes
Plane = tuple[str, tuple[Mask, ...]]                    # member name, its image's masks in file order


def _listed(items: list, shown: int = SHOWN) -> str:
    more = f" and {len(items) - shown} more" if len(items) > shown else ""
    return ", ".join(str(i) for i in items[:shown]) + more


def _whole(v: object) -> bool:
    """A whole number that is not a truth value."""
    return isinstance(v, int) and not isinstance(v, bool)


def _key(v: object) -> bool:
    """An id that images and annotations can be matched by."""
    return isinstance(v, (int, str)) and not isinstance(v, bool)


def _unpacked(text: str, what: str) -> list[int]:
    """The run lengths of a packed COCO run-length string (pycocotools' rleFrString). Each number is a row of
    characters holding 5 bits each, lowest first, counted from '0' (48): bit 5 says that another character
    follows, and bit 4 of the last one is the sign. From the fourth number on, a number is the difference to the
    one two before it."""
    counts: list[int] = []
    value = shift = 0
    for ch in text:
        c = ord(ch) - 48
        if not 0 <= c < 64:
            raise ValueError(f"{what}: character {ch!r} is not one of a packed COCO run-length string (the 64 "
                             "characters from '0' to 'o')")
        value |= (c & 0x1F) << shift
        shift += 5
        if c & 0x20:
            if shift >= 5 * DIGITS:
                raise ValueError(f"{what}: a number of more than {DIGITS} characters in the run-length string")
            continue
        if c & 0x10:
            value -= 1 << shift
        counts.append(value + counts[-2] if len(counts) > 2 else value)
        value = shift = 0
    if shift:
        raise ValueError(f"{what}: the run-length string ends inside a number")
    return counts


def _mask(annotation: dict, grid: Grid, value: int, what: str) -> Mask:
    """One annotation's mask, checked: (value, pixels covered, changes). `changes` are the places, counted down
    the columns of the image (pixel (row y, column x) is x * height + y), where the mask turns from 0 to 1 and
    back, in order; a mask that ends in 1 has an odd number of them."""
    seg = annotation.get("segmentation")
    if isinstance(seg, list):
        raise ValueError(f"{what}: the segmentation is {'polygon rings' if seg else 'empty'} ({str(seg)[:60]}), "
                         "not a run-length mask {size, counts}; this snippet reads run-length masks only (the "
                         "coco polygon snippets read rings)")
    if not isinstance(seg, dict) or not isinstance(seg.get("counts"), (str, list)):
        raise ValueError(f"{what}: the segmentation is no run-length mask {{size: [height, width], counts}} with "
                         f"`counts` a string or a list: {str(seg)[:80]}")
    if seg.get("size") != list(grid):
        raise ValueError(f"{what}: a run-length mask of size {seg.get('size')!r} (height, width) on an image whose "
                         f"`images` entry states {list(grid)}; the mask is not on this image's pixels")
    counts = seg["counts"]
    if isinstance(counts, str):
        counts = _unpacked(counts, what)
    elif not all(_whole(c) for c in counts):
        raise ValueError(f"{what}: run lengths that are not whole numbers: {str(counts)[:80]}")
    pixels = grid[0] * grid[1]
    if any(c < 0 for c in counts):
        raise ValueError(f"{what}: a run length below 0 ({min(counts)}) among its {len(counts)}")
    if sum(counts) != pixels:
        raise ValueError(f"{what}: the {len(counts)} run lengths add up to {sum(counts)}, not to the {pixels} "
                         f"pixels of the mask's size {list(grid)}")
    edges = np.cumsum(np.asarray(counts, dtype=np.int64))
    return value, int(sum(counts[1::2])), edges[:-1].astype(np.int32 if pixels < 2 ** 31 else np.int64)


def _bind(data: bytes, where: str, names: list[str], glob: str, categories: list[str] | None,
          ids: str) -> tuple[list[Plane], Grid]:
    """The planes of the members `names`, from the COCO file `data`: each member's `images` entry and the masks of
    its annotations of the chosen categories, in file order; and the one grid the entries state."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{where}: not JSON: {e}") from None
    if not (isinstance(doc, dict) and all(isinstance(doc.get(k), list) and all(isinstance(e, dict) for e in doc[k])
                                          for k in ("images", "annotations", "categories"))):
        raise ValueError(f"{where}: not a COCO file: it needs the lists `images`, `annotations` and `categories`"
                         + (f"; the file has {_listed(sorted(map(str, doc)))}" if isinstance(doc, dict) else ""))

    cats: dict[int, str] = {}
    for c in doc["categories"]:
        if not (_whole(c.get("id")) and isinstance(c.get("name"), str)) or c["id"] in cats:
            raise ValueError(f"{where}: a category needs a whole number `id` of its own and a `name`, got "
                             f"{str(c)[:120]}")
        cats[c["id"]] = c["name"]

    # each member's entry: the one whose file_name is the member's name, or the end of it from a folder on
    by_name: dict[str, list[int]] = {}
    for i, im in enumerate(doc["images"]):
        if not isinstance(im.get("file_name"), str) or not im["file_name"]:
            raise ValueError(f"{where}: an `images` entry has no `file_name`: {str(im)[:120]}")
        by_name.setdefault(im["file_name"].rpartition("/")[2], []).append(i)
    used: dict[int, str] = {}
    missing: list[str] = []
    for name in names:
        found = [i for i in by_name.get(name.rpartition("/")[2], [])
                 if f"/{name}".endswith(f"/{doc['images'][i]['file_name']}")]
        if len(found) > 1:
            raise ValueError(f"{where}: {len(found)} `images` entries have the file name of the member {name!r} "
                             f"(ids {_listed([doc['images'][i].get('id') for i in found])}); a plane needs "
                             "exactly one")
        if not found:
            missing.append(name)
        elif found[0] in used:
            raise ValueError(f"{where}: the members {used[found[0]]!r} and {name!r} both end in the file name "
                             f"{doc['images'][found[0]]['file_name']!r} of one `images` entry, so the file does "
                             "not tell them apart; narrow params.glob to the folder the file is about")
        else:
            used[found[0]] = name
    if missing:
        raise ValueError(f"{where}: {len(missing)} of the {len(names)} members params.glob {glob!r} matches have "
                         f"no `images` entry (an entry's file_name must be the member's name or the end of it "
                         f"from a folder on): {_listed(missing, 10)}. The file lists {len(doc['images'])} images, "
                         f"file_name e.g. {_listed([im['file_name'] for im in doc['images']], 5)}. An image the "
                         "file does not list is not known to be free of objects and gets no plane here: narrow "
                         "the glob to the images the file lists (a COCO file per split lists its own folder)")

    entries = {name: doc["images"][i] for i, name in used.items()}
    id_count: dict[object, int] = {}
    for im in doc["images"]:
        if _key(im.get("id")):
            id_count[im["id"]] = id_count.get(im["id"], 0) + 1
    sizes: dict[Grid, int] = {}
    for name, im in entries.items():
        if not _key(im.get("id")) or id_count[im["id"]] != 1:
            raise ValueError(f"{where}: the `images` entry of {name!r} has the id {im.get('id')!r}, which "
                             f"{'is no id' if not _key(im.get('id')) else 'other entries have too'}; its "
                             "annotations cannot be told")
        h, w = im.get("height"), im.get("width")
        if not (_whole(h) and _whole(w) and h > 0 and w > 0):
            raise ValueError(f"{where}: the `images` entry of {name!r} states height {h!r} and width {w!r}, not "
                             "a size in pixels; a run-length mask is laid out on the grid its image's entry states")
        sizes[(h, w)] = sizes.get((h, w), 0) + 1
    if len(sizes) > 1:
        raise ValueError(f"{where}: the `images` entries of the {len(names)} members params.glob {glob!r} matches "
                         "state more than one size (height x width: number of images): "
                         + ", ".join(f"{h}x{w}: {n}" for (h, w), n in sorted(sizes.items()))
                         + "; an array has one height and width and this snippet pads nothing, so bind one array "
                         "per size, with a glob that matches the images of that size only")
    grid = next(iter(sizes))

    of_image: dict[object, list[dict]] = {}
    wanted = {im["id"] for im in entries.values()}
    for a in doc["annotations"]:        # annotations of an image_id that no bound entry has are not read
        if _key(a.get("image_id")) and a["image_id"] in wanted:
            of_image.setdefault(a["image_id"], []).append(a)
    number: dict[int, int] = {}         # category id -> its annotations on the bound images
    for group in of_image.values():
        for a in group:
            category = a.get("category_id")
            if not _whole(category) or category not in cats:
                raise ValueError(f"{where}: annotation {a.get('id')!r} has category_id {category!r}, which is "
                                 f"none of the file's categories (id, name) {sorted(cats.items())}")
            number[category] = number.get(category, 0) + 1
    offers = (f"the file's categories, with their annotations on the {len(names)} images of this array, are "
              + _listed([f"{cats[i]!r} (id {i}): {number.get(i, 0)}" for i in sorted(cats)]))
    chosen = set(cats)
    if categories is not None:
        chosen = set()
        for name in categories:
            found = [i for i, n in cats.items() if n == name]
            if len(found) != 1:
                raise ValueError(f"{where}: params.categories names {name!r}, which is the name of {len(found)} "
                                 f"categories; {offers}")
            if not number.get(found[0]):
                raise ValueError(f"{where}: params.categories names {name!r}, which no annotation of the "
                                 f"{len(names)} images is of; {offers}")
            chosen.add(found[0])

    planes: list[Plane] = []
    for name in names:
        im = entries[name]
        masks: list[Mask] = []
        for a in of_image.get(im["id"], []):
            if a["category_id"] not in chosen:
                continue
            what = f"{where}: annotation {a.get('id')!r} of {im['file_name']!r}"
            value = len(masks) + 1 if ids == "instance" else a["category_id"]
            if not 1 <= value <= IDS_MAX:
                raise ValueError(f"{what} needs the id {value} "
                                 f"({'its number in its image' if ids == 'instance' else 'its COCO category id'}), "
                                 f"outside 1..{IDS_MAX}: 0 is background and the array is uint16; {offers}")
            if ids == "instance" and a.get("iscrowd"):
                raise ValueError(f"{what}: iscrowd is {a['iscrowd']!r}, one mask over a group of objects, which "
                                 "is no instance; params.ids 'semantic' reads it as its category, and "
                                 f"params.categories leaves a category out; {offers}")
            masks.append(_mask(a, grid, value, what))
        planes.append((name, tuple(masks)))
    return planes, grid


def _paint(masks: tuple[Mask, ...], grid: Grid) -> np.ndarray:
    """One image's masks on a plane of zeros. The masks covering more pixels are painted first, so where two
    overlap the smaller is on top (the later in the file among equals). 0 is background."""
    h, w = grid
    flat = np.zeros(h * w, np.uint16)       # down the columns, as the runs go; turned at the end
    for value, _, changes in sorted(masks, key=lambda m: -m[1]):
        if not len(changes):
            continue                        # a mask without a pixel
        first = int(changes[0])
        stop = h * w if len(changes) % 2 else int(changes[-1])
        # the mask is 1 after an odd number of changes; two at one place (a run of length 0) undo each other
        ones = np.cumsum(np.bincount(changes - first, minlength=stop - first + 1)[:stop - first]) & 1
        flat[first:stop][ones.astype(bool)] = value
    return np.ascontiguousarray(flat.reshape(w, h).T)


class _Planes:
    """One image per z plane, uint16 ids."""
    access = "plane"            # a mask's runs go down the columns of the whole image
    voxel_size_nm = None        # a COCO file states no pixel size

    def __init__(self, planes: list[Plane], grid: Grid):
        self._planes, self._grid = planes, grid
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "zyx"
        self.shape = (len(planes), *grid)
        self.dtype = np.dtype(np.uint16)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._grid, bool)[inner].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, _paint(self._planes[k][1], self._grid))
        return self._last[1]


def _folders(members: list[str]) -> str:
    """The zip's folders with what they hold, by file extension: what `params.glob` is chosen from."""
    folders: dict[str, dict[str, int]] = {}
    for n in members:
        folder, _, last = n.rpartition("/")
        ext = "." + last.rpartition(".")[2].lower() if "." in last else "(no extension)"
        held = folders.setdefault(folder, {})
        held[ext] = held.get(ext, 0) + 1
    lines = [f"{folder + '/' if folder else '(top level)'}: " + " + ".join(f"{n} {e}" for e, n in sorted(held.items()))
             for folder, held in sorted(folders.items())]
    return "the zip's folders (folder: its files by extension) are " + _listed(lines)


def open_array(src: Source, io: IO) -> Array:
    glob, annotations = src.params.get("glob"), src.params.get("annotations")
    categories, ids = src.params.get("categories"), src.params.get("ids", "instance")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if categories is not None and not (isinstance(categories, list) and categories
                                       and all(isinstance(n, str) and n for n in categories)
                                       and len(set(categories)) == len(categories)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {categories!r}")
    member = src.urls[0].rpartition("::")[2] if len(src.urls) == 1 and "::" in src.urls[0] else ""
    if len(src.urls) != 1 or member.lower().endswith(".json") or any(ch in member for ch in "*?["):
        raise ValueError(f"the urls must be one url, the zip that holds the images and the COCO file, got "
                         f"{list(src.urls)}; the pattern for the images inside it goes in params.glob and the "
                         "COCO file's member name in params.annotations")
    url = src.urls[0]
    members = [n for n in io.list(url) if not n.endswith("/")]

    problems = []
    names = sorted(n for n in members if fnmatchcase(n, glob)) if isinstance(glob, str) and glob else []
    if not names:
        problems.append(f"params.glob must be a pattern over the member names of {url} that matches the images "
                        f"(fnmatch, `*` also crosses `/`), e.g. 'test/images/*.png'; got {glob!r}, which matches "
                        f"nothing; {_folders(members)}")
    if not isinstance(annotations, str) or annotations not in members:
        jsons = sorted(n for n in members if n.lower().endswith(".json"))
        problems.append(f"params.annotations must be the member name of the COCO file in {url}; got "
                        f"{annotations!r}, which is no member; its .json members are {_listed(jsons)}"
                        if jsons else
                        f"params.annotations must be the member name of the COCO file in {url}, got "
                        f"{annotations!r}; the zip has no .json member, so this snippet cannot read it")
    elif annotations in names:
        problems.append(f"params.glob {glob!r} matches the COCO file {annotations!r} itself; it must match the "
                        "images only")
    if problems:
        raise ValueError("; ".join(problems))

    where = f"{url}::{annotations}"
    planes, grid = _bind(io.fetch(where).read_bytes(), where, names, glob, categories, ids)     # parsed whole
    return _Planes(planes, grid)
