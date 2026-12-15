"""The bounding boxes of the MS COCO JSON files in a zip, for JPEG images of differing height and width in the
same zip: one image per z plane (`zyx`, uint32), the boxes of the named categories filled with instance ids.
A label only; the images are read by `jpeg-zip-canvas-glob`, and this snippet puts each image's boxes where that
one puts the image.

An array has one shape, so every plane is `params.canvas` (height, width). The raw reader puts an image of h x w
unchanged at row (height - h) // 2 and column (width - w) // 2 of its plane; the boxes are moved by the same
offset, and the rest of the plane is 0.

The one url names the zip. `params.glob` picks the JPEGs among its members, as the raw's binding does, and
`params.coco` the COCO members, of which there may be several (one per split, each beside its JPEGs). An image's
height and width are the ones its `images[]` entry states, so `open_array` reads the zip's directory and the
COCO members and no image. `read` reads the start of a plane's JPEG, up to its frame header, and raises when the
size stated there is not the entry's: the raw is placed by the one and the boxes by the other.
"""
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, Iterator
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SHOWN = 12          # folders, files or categories an error lists before it is cut
TOP = 3             # the highest and the widest images an error names
# the JPEG markers that start a frame header (SOF0-SOF15 without DHT, JPG and DAC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Box = tuple[int, int, int, int, int]    # y0, x0, y1, x1 on the canvas (the pixels [y0, y1) x [x0, x1)), value


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


def _jpeg_size(fh: BinaryIO, name: str) -> tuple[int, int]:
    """(height, width) as the frame header of the JPEG stream `fh` states them. Reads up to that header only."""
    if fh.read(3) != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (it does not start FF D8 FF)")
    head = b"\xff" + fh.read(3)
    while len(head) == 4 and head[0] == 0xFF:
        if head[1] == 0xFF:                 # a fill byte before the marker
            head = head[1:] + fh.read(1)
            continue
        length = int.from_bytes(head[2:], "big")
        if head[1] in SOF:
            frame = fh.read(5)              # sample precision, then height and width, two bytes each
            if len(frame) == 5:
                return int.from_bytes(frame[1:3], "big"), int.from_bytes(frame[3:5], "big")
            break
        if head[1] in (0xDA, 0xD9) or length < 2 or len(fh.read(length - 2)) != length - 2:
            break
        head = fh.read(4)
    raise ValueError(f"{name}: no JPEG frame header (SOF) before its image data, so the file does not state its "
                     "height and width")


class _Boxes:
    """The boxes of each image filled on its plane, 0 where none is. A plane's boxes are kept largest first, so
    painting them in order leaves the smaller of two overlapping boxes on top."""
    axes = "zyx"
    dtype = np.dtype("uint32")
    access = "plane"            # a plane costs the start of one JPEG (its size) once; the boxes cost no bytes
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's JFIF density is a print size

    def __init__(self, zf: ZipFile, url: str, members: list[str], sizes: list[tuple[int, int]],
                 stated: list[str], boxes: list[list[Box]], canvas: tuple[int, int]):
        self._zip, self._url, self._members, self._sizes, self._stated = zf, url, members, sizes, stated
        self._boxes = boxes
        self.shape = (len(members), *canvas)
        self._checked: set[int] = set()     # the planes whose JPEG has the size its entry states

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._region(range(self.shape[0])[z], region)    # IndexError when out of range, like numpy
        planes = [self._region(k, region) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            kept = [len(range(n)[region.get(a, slice(None))]) for a, n in zip(self.axes[1:], self.shape[1:])
                    if isinstance(region.get(a, slice(None)), slice)]
            return np.empty((0, *kept), self.dtype)
        return np.stack(planes)

    def _check(self, k: int) -> None:
        """Raises unless the JPEG of plane k has the height and width its `images[]` entry states."""
        if k in self._checked:
            return
        name = f"{self._url}::{self._members[k]}"
        with self._zip.open(self._members[k]) as fh:
            size = _jpeg_size(fh, name)
        if size != self._sizes[k]:
            raise ValueError(f"{name}: the JPEG is {size[0]}x{size[1]} (height x width), but its images[] entry "
                             f"in {self._stated[k]} states {self._sizes[k][0]}x{self._sizes[k][1]}. The raw "
                             "reader centres the image by the JPEG's size and this one centres its boxes by the "
                             "entry's, so the two must agree (an entry with height and width exchanged, or an "
                             "annotation tool that applied an EXIF orientation, gives boxes of another grid)")
        self._checked.add(k)

    def _region(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        _, ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        self._check(k)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for by0, bx0, by1, bx1, value in self._boxes[k]:
            a0, a1, b0, b1 = max(y0, by0), min(y1, by1), max(x0, bx0), min(x1, bx1)
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0] = value
        return np.array(out[yi][..., xi])


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:
            # unbuffered: `io` keeps the blocks it has read, and the start of a JPEG is then one block, not two
            return ZipFile(io.open(url))
        except NeedsFetch:      # raised by the first read (the directory) when the server ignores Range
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the binding's one url is the zip that holds the images and "
                         "the COCO JSON files, as the raw's binding gives it, and the members inside it are named "
                         "by params.glob and params.coco") from None


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS resource fork: it has the name of a file of the zip and none of its content."""
    return name.startswith("__MACOSX/") or name.rpartition("/")[2].startswith("._")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in names:
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the images' names and are not images
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    return _cut([f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order])


def _strings(value: object, what: str, example: str) -> list[str] | None:
    """A param that is one string or a list of them, as a list; None when it is not given."""
    items = [value] if isinstance(value, str) else value
    if items is None:
        return None
    if not isinstance(items, list) or not items or not all(isinstance(v, str) and v for v in items):
        raise ValueError(f"params.{what} must be a list of strings such as {example}, got {value!r}")
    return items


def _images(names: list[str], glob: object, url: str) -> list[str]:
    """The members `glob` matches, sorted by name as strings: the order `jpeg-zip-canvas-glob` gives its planes."""
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/*_images/*.jpeg', got {glob!r}")
    matched = sorted(n for n in names if fnmatchcase(n, glob or ""))
    if not matched:
        what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob the fnmatch pattern over the member names that the raw's "
                         f"binding gives for the JPEGs, anchored at their folder, such as '<folder>/*.jpeg'. "
                         f"{url} holds: {_folders(names)}")
    return matched


def _documents(zf: ZipFile, names: list[str], coco: object, url: str) -> list[tuple[str, dict]]:
    """(member name, COCO document) of every member a `coco` pattern matches, sorted by name."""
    patterns = _strings(coco, "coco", "['set/*_images/*.json']")
    offer = sorted((n for n in names if n.lower().endswith(".json")), key=lambda n: (_sidecar(n), n))
    offered = (f"The zip's .json members: {_cut([f'{n} ({zf.getinfo(n).file_size:,} B)' for n in offer]) or 'none'}"
               f". The zip holds: {_folders(names)}")
    if patterns is None:
        raise ValueError("params.coco is missing: it lists the zip members that hold the MS COCO JSON files "
                         "(images, annotations, categories) of the images, by name or by fnmatch pattern over "
                         f"the member names. {offered}")
    idle = [p for p in patterns if not any(fnmatchcase(n, p) for n in names)]
    if idle:
        raise ValueError(f"params.coco {idle} matches no member of {url}. {offered}")
    docs = []
    for name in sorted(n for n in names if any(fnmatchcase(n, p) for p in patterns)):
        where = f"{url}::{name}"
        narrow = ("; name the COCO files in params.coco more narrowly (a pattern such as '*.json' also takes in "
                  "macOS sidecars like '__MACOSX/set/._train.json')")
        try:
            doc = json.loads(zf.read(name).decode("utf-8-sig"))
        except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
            raise ValueError(f"{where}, which params.coco matches, is not a UTF-8 JSON document ({e}){narrow}"
                             ) from None
        if not isinstance(doc, dict) or not all(isinstance(doc.get(k), list)
                                                for k in ("images", "annotations", "categories")):
            keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
            raise ValueError(f"{where}, which params.coco matches, is not an MS COCO JSON (no `images`, "
                             f"`annotations` and `categories` lists); it holds {str(keys)[:300]}{narrow}")
        docs.append((name, doc))
    return docs


def _whole(value: object) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float)
                                                                        and value.is_integer())


def _entries(docs: list[tuple[str, dict]], members: list[str], url: str) -> list[tuple[int, dict]]:
    """(index of its COCO file, `images[]` entry) of each member. An entry is a member's when its `file_name` is
    the member's name or the end of its path (`file_name` 'a.jpeg' or 'val_images/a.jpeg' for the member
    'set/val_images/a.jpeg'). When several COCO files have such an entry, the file in the member's own folder, or
    else in the nearest folder above it, is the one."""
    by_name: list[dict[str, list[dict]]] = []
    for _, doc in docs:
        by_name.append({})
        for e in doc["images"]:
            if isinstance(e, dict) and isinstance(e.get("file_name"), str):
                by_name[-1].setdefault(e["file_name"], []).append(e)
    found: list[tuple[int, dict]] = []
    lost: list[str] = []
    taken: dict[tuple[int, str], str] = {}
    for member in members:
        best: list[tuple[int, int, str]] = []       # (how near the COCO file is, its index, the file_name)
        for d, (name, _) in enumerate(docs):
            tail = member
            while tail not in by_name[d] and "/" in tail:
                tail = tail.partition("/")[2]
            if tail in by_name[d]:
                folder = name.rpartition("/")[0]
                near = 0 if not folder else len(folder) + 1 if member.startswith(folder + "/") else -1
                best.append((near, d, tail))
        if not best:
            lost.append(member)
            continue
        best = [b for b in best if b[0] == max(b[0] for b in best)]
        _, d, tail = best[0]
        if len(best) > 1 or len(by_name[d][tail]) > 1:
            where = _cut([f"{docs[b[1]][0]} ({len(by_name[b[1]][b[2]])} with file_name {b[2]!r})" for b in best])
            raise ValueError(f"{url}: several images[] entries could be the one of {member}: {where}; which one "
                             "states its size and its boxes cannot be told. Name fewer files in params.coco")
        if (d, tail) in taken:
            raise ValueError(f"{url}::{docs[d][0]}: its images[] entry {tail!r} is the only one for both "
                             f"{taken[d, tail]} and {member}; narrow params.glob to the folder the COCO file "
                             "annotates")
        taken[d, tail] = member
        entry = by_name[d][tail][0]
        if not (_whole(entry.get("id")) or isinstance(entry.get("id"), str)) or not all(
                _whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{url}::{docs[d][0]}: the images[] entry of {tail!r} has no id or no whole-number "
                             f"height and width: {str(entry)[:200]}")
        found.append((d, entry))
    if lost:
        like = _cut([f"{name}: {', '.join(sorted(by_name[d])[:3]) or 'no file_name'}"
                     for d, (name, _) in enumerate(docs)])
        raise ValueError(f"{url}: {len(lost)} of the {len(members)} files params.glob matches have no images[] "
                         f"entry in the COCO files params.coco names ({_cut(lost)}), so nothing states their "
                         f"size or whether they have boxes. The file_name values are like {like}; a member "
                         "belongs to the entry whose file_name is its name or the end of its path. The label "
                         "needs the raw's glob, so bind such files and the others as two raws, or name the COCO "
                         "file that holds them in params.coco")
    idle = sorted(set(range(len(docs))) - {d for d, _ in found})
    if idle:
        raise ValueError(f"{url}: params.coco takes in {_cut([docs[d][0] for d in idle])}, which has no "
                         f"images[] entry for any of the {len(members)} files params.glob matches; a COCO file "
                         "that annotates none of the array's images is a mistake, so name the others only")
    ids = Counter((d, e["id"]) for d, e in found)
    if len(ids) != len(found):
        d, i = ids.most_common(1)[0][0]
        raise ValueError(f"{url}::{docs[d][0]}: images[] gives the id {i!r} to several of the files matched, so "
                         "their annotations cannot be told apart")
    return found


def _pixels(start: float, length: float) -> tuple[int, int]:
    """The pixels [a, b) of an axis whose centres lie in [start, start + length); for a box that thin that it
    holds no centre, the one pixel under its middle."""
    a, b = math.ceil(start - 0.5), math.ceil(start + length - 0.5)
    if a >= b:
        a = math.floor(start + length / 2)
        b = a + 1
    return a, b


def _named(docs: list[tuple[str, dict]]) -> list[dict[object, str]]:
    """Each COCO file's `categories[]` as id -> name."""
    return [{c.get("id"): str(c.get("name")) for c in doc["categories"]
             if isinstance(c, dict) and (_whole(c.get("id")) or isinstance(c.get("id"), str))} for _, doc in docs]


def _annotations(docs: list[tuple[str, dict]],
                 slot: dict[tuple[int, object], int]) -> Iterator[tuple[int, int, dict, int]]:
    """(index of its COCO file, index in `annotations[]`, annotation, plane) of every annotation of an image of
    the array, file by file in `annotations[]` order. Annotations of other images (or of none) are not looked
    at, whatever they hold."""
    for d, (_, doc) in enumerate(docs):
        for n, a in enumerate(doc["annotations"]):
            image = a.get("image_id") if isinstance(a, dict) else None
            if (_whole(image) or isinstance(image, str)) and (d, image) in slot:
                yield d, n, a, slot[d, image]


def _offer(docs: list[tuple[str, dict]], slot: dict[tuple[int, object], int]) -> str:
    """What the COCO files offer `categories`: each category name with its ids and its annotations on the
    array's images."""
    names = _named(docs)
    count: Counter = Counter()
    planes: dict[str, set[int]] = {}
    ids: dict[str, set] = {}
    for table in names:
        for i, name in table.items():
            ids.setdefault(name, set()).add(i)
            count[name] += 0        # listed in the files' own order, also when nothing is annotated with it
    for d, _, a, k in _annotations(docs, slot):
        key = a.get("category_id")
        name = names[d].get(key if _whole(key) or isinstance(key, str) else None,
                            f"(category_id {key!r}, not in categories[])")
        count[name] += 1
        planes.setdefault(name, set()).add(k)
    return _cut([f"{name!r} (id {', '.join(str(i) for i in sorted(ids.get(name, ['-']), key=str))}; {c} "
                 f"annotations on {len(planes.get(name, ()))} images)" for name, c in count.items()]) or "none"


def _boxes(docs: list[tuple[str, dict]], entries: list[tuple[int, dict]], offsets: list[tuple[int, int]],
           categories: list[str], url: str) -> list[list[Box]]:
    """Each image's boxes of the named categories in canvas pixels, largest first, numbered from 1 within the
    image in `annotations[]` order."""
    slot = {(d, e["id"]): k for k, (d, e) in enumerate(entries)}
    names = _named(docs)
    chosen: list[set] = []
    for d, (name, _) in enumerate(docs):
        chosen.append(set())
        for want in categories:
            ids = [i for i, n in names[d].items() if n == want]
            if len(ids) != 1:
                raise ValueError(f"params.categories: {want!r} is {'not a' if not ids else 'more than one'} "
                                 f"category of {url}::{name}, whose categories[] are "
                                 f"{_cut([f'{n!r} (id {i})' for i, n in names[d].items()]) or 'none'}. A name must "
                                 "be exactly one category of every COCO file. Over the array's images the files "
                                 f"offer: {_offer(docs, slot)}")
            chosen[-1].add(ids[0])
    drawn: list[list[tuple[int, Box]]] = [[] for _ in entries]
    for d, n, a, k in _annotations(docs, slot):
        key = a.get("category_id")
        if not (_whole(key) or isinstance(key, str)) or key not in chosen[d]:
            continue            # another category: neither painted nor numbered
        h, w = int(entries[k][1]["height"]), int(entries[k][1]["width"])
        what = (f"{url}::{docs[d][0]}: annotation {a.get('id')!r} (annotations[{n}]) of "
                f"{entries[k][1]['file_name']!r}")
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{what}: bbox is not a list of four numbers [x, y, width, height]: {str(bbox)[:80]}")
        if not (bbox[2] > 0 and bbox[3] > 0):
            raise ValueError(f"{what}: bbox {bbox} has no positive width and height; COCO's bbox is "
                             "[x, y, width, height]")
        (x0, x1), (y0, y1) = _pixels(bbox[0], bbox[2]), _pixels(bbox[1], bbox[3])
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)     # over the edge: cut to the image
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{what}: bbox {bbox} lies outside its image of {h}x{w} (height x width)")
        top, left = offsets[k]
        # numbered in annotations[] order within the image, from 1
        drawn[k].append(((y1 - y0) * (x1 - x0), (y0 + top, x0 + left, y1 + top, x1 + left, len(drawn[k]) + 1)))
    # sorted is stable: among boxes of as many pixels the later one in annotations[] is painted last, on top
    return [[box for _, box in sorted(plane, key=lambda t: -t[0])] for plane in drawn]


def _measured(members: list[str], sizes: list[tuple[int, int]]) -> tuple[tuple[int, int], str]:
    """The canvas that holds every image, and what the images' sizes offer a binding that chooses one."""
    need = (max(h for h, _ in sizes), max(w for _, w in sizes))

    def top(axis: int) -> str:
        order = sorted(range(len(sizes)), key=lambda k: -sizes[k][axis])[:TOP]
        return ", ".join(f"{members[k].rpartition('/')[2]} {sizes[k][0]}x{sizes[k][1]}" for k in order)

    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * need[0] * need[1])
    return need, (f"the {len(sizes)} images matched are {min(h for h, _ in sizes)} to {need[0]} high and "
                  f"{min(w for _, w in sizes)} to {need[1]} wide by their images[] entries ({len(set(sizes))} "
                  f"different sizes, height x width; the highest: {top(0)}; the widest: {top(1)}), so the canvas "
                  f"that holds them all is [{need[0]}, {need[1]}], and {fill:.1%} of that array would be fill")


def _member(url: str) -> str | None:
    """The part of a url after its first `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas = p.get("canvas")
    categories = _strings(p.get("categories"), "categories", "['Parasite']")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    inner = _member(src.urls[0]) if len(src.urls) == 1 else None
    if len(src.urls) != 1 or (inner is not None and ("::" in inner or any(ch in inner for ch in "*?["))):
        raise ValueError("the binding gives one url, the zip that holds the images and the COCO JSON files, as "
                         f"the raw's binding gives it (got {list(src.urls)}); the images' pattern goes in "
                         "params.glob and the COCO members' names in params.coco")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    members = _images(names, p.get("glob"), url)
    docs = _documents(zf, names, p.get("coco"), url)
    entries = _entries(docs, members, url)
    sizes = [(int(e["height"]), int(e["width"])) for _, e in entries]
    need, measured = _measured(members, sizes)
    missing = []
    if canvas is None:
        missing.append(f"params.canvas is missing: {measured}. Give the label the canvas of the raw it pairs "
                       "with, which has to hold them all")
    if categories is None:
        slot = {(d, e["id"]): k for k, (d, e) in enumerate(entries)}
        missing.append("params.categories is missing: it lists the names of the categories whose boxes are "
                       f"read. Over the array's images the COCO files offer: {_offer(docs, slot)}")
    if missing:
        raise ValueError(". ".join(missing))
    ny, nx = int(canvas[0]), int(canvas[1])
    over = [f"{m.rpartition('/')[2]} {h}x{w}" for m, (h, w) in zip(members, sizes) if h > ny or w > nx]
    if over:
        raise ValueError(f"params.canvas {ny}x{nx} (height x width) is smaller than {len(over)} of the images "
                         f"({_cut(over)}); nothing is cropped: {measured}")
    offsets = [((ny - h) // 2, (nx - w) // 2) for h, w in sizes]
    boxes = _boxes(docs, entries, offsets, categories, url)
    return _Boxes(zf, url, members, sizes, [f"{url}::{docs[d][0]}" for d, _ in entries], boxes, (ny, nx))
