"""JPEG pictures of differing height and width, members of one zip, with the bounding boxes that one MS COCO
JSON in the same zip holds for them: one picture per z plane with red, green and blue as the c axis (`zcyx`,
uint8), or, with `params.boxes`, each picture's `bbox` annotations as filled boxes on the same plane (`zyx`).

An array has one shape, so every plane is `params.canvas` (height, width). A picture's pixels sit unchanged in
the centre of its plane, its boxes are moved by the same offset, and the rest of the plane is 0. Nothing is
cropped or resampled.

The one url names the zip. `params.glob` (less `params.exclude`) picks the JPEGs among its members and
`params.coco` names the COCO member. A picture's height and width are the ones its `images[]` entry states, so
`open_array` reads the zip's directory and the COCO member and no picture: it knows every plane's place, and
without `params.canvas` it raises with the sizes and the canvas that holds them all. `read` decodes the pictures
it is asked for and checks each against the size the COCO file states for it.
"""
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
JPEG = b"\xff\xd8\xff"
BLOCK = 1 << 20     # `io` keeps a range-read file in blocks of this size
SHOWN = 12          # folders, files or classes an error lists before it is cut
TOP = 3             # the highest and the widest pictures an error names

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


class _Stack:
    """One picture per z plane, each plane a canvas of zeros with the picture (or its boxes) in the centre."""
    access = "plane"            # the unit a read costs: one picture decoded whole (boxes cost no bytes at all)
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's JFIF density is a print size

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def _region(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        raise NotImplementedError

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


class _Pictures(_Stack):
    """The JPEGs as (3, Y, X) planes, c = R, G, B. A grey JPEG is R = G = B."""
    axes = "zcyx"
    dtype = np.dtype("uint8")

    def __init__(self, zf: ZipFile, url: str, coco: str, members: list[str], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        self._zip, self._url, self._coco, self._members, self._sizes = zf, url, coco, members, sizes
        self.shape = (len(members), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last picture decoded, for its other c planes

    def _picture(self, k: int) -> np.ndarray:
        """Picture k as the JPEG holds it, (h, w, 3) RGB."""
        if self._last is None or self._last[0] != k:
            name = f"{self._url}::{self._members[k]}"
            data = self._zip.read(self._members[k])     # zipfile inflates the member and checks its CRC
            if data[:3] != JPEG:
                raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r})")
            img = np.asarray(imagecodecs.jpeg_decode(data))
            if img.dtype != self.dtype or img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] != 3):
                raise ValueError(f"{name}: the JPEG decoded as {img.dtype} {img.shape}; this snippet reads 8-bit "
                                 "grey (Y, X) and three-sample (Y, X, 3) JPEGs only")
            if img.shape[:2] != self._sizes[k]:
                raise ValueError(f"{name}: the JPEG is {img.shape[0]}x{img.shape[1]} (height x width), but its "
                                 f"images[] entry in {self._coco} states {self._sizes[k][0]}x{self._sizes[k][1]}; "
                                 "the planes and the boxes are placed by the COCO file's sizes, so the two must "
                                 "agree (an EXIF orientation is not applied to the pixels)")
            if img.ndim == 2:                           # grey: the same value in R, G and B
                img = np.repeat(img[:, :, None], 3, axis=2)
            self._last = (k, img)
        return self._last[1]

    def _region(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        _, _, ny, nx = self.shape
        c0, c1, ci = _span(region.get("c", slice(None)), 3)
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        (h, w), img = self._sizes[k], self._picture(k)
        top, left = (ny - h) // 2, (nx - w) // 2
        out = np.zeros((c1 - c0, y1 - y0, x1 - x0), self.dtype)
        a0, a1, b0, b1 = max(y0, top), min(y1, top + h), max(x0, left), min(x1, left + w)
        if a0 < a1 and b0 < b1 and c0 < c1:
            out[:, a0 - y0:a1 - y0, b0 - x0:b1 - x0] = np.moveaxis(
                img[a0 - top:a1 - top, b0 - left:b1 - left, c0:c1], 2, 0)
        return np.array(out[ci][..., yi, :][..., xi])


class _Boxes(_Stack):
    """The boxes of each picture filled on its plane, 0 where none is. A plane's boxes are kept largest first,
    so painting them in order leaves the smaller of two overlapping boxes on top."""
    axes = "zyx"

    def __init__(self, boxes: list[list[Box]], canvas: tuple[int, int], dtype: np.dtype):
        self._boxes, self.dtype = boxes, dtype
        self.shape = (len(boxes), *canvas)

    def _region(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        _, ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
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
        fh = io.open(url)
        # zipfile reads a member in pieces of a few KiB; a buffer of one block serves them from one read
        return ZipFile(BufferedReader(fh, BLOCK) if isinstance(fh, RawIOBase) else fh)
    except NeedsFetch:      # raised by the first read (the directory) when the server ignores Range
        return ZipFile(io.fetch(url))


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in names:
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    return _cut([f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order])


def _pick(names: list[str], glob: object, exclude: object, url: str) -> list[str]:
    """The members `glob` matches less the ones an `exclude` pattern matches, sorted by name as strings."""
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*.jpg', got {glob!r}")
    patterns = [exclude] if isinstance(exclude, str) else [] if exclude is None else exclude
    if not isinstance(patterns, list) or not all(isinstance(e, str) and e for e in patterns):
        raise ValueError("params.exclude must be an fnmatch pattern over the member names or a list of them, got "
                         f"{exclude!r}")
    matched = sorted(n for n in names if fnmatchcase(n, glob or ""))
    if not matched:
        what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob an fnmatch pattern over the member names for the JPEGs, "
                         f"anchored at their folder, such as '<folder>/*.jpg'. {url} holds: {_folders(names)}")
    idle = [e for e in patterns if not any(fnmatchcase(n, e) for n in matched)]
    if idle:
        raise ValueError(f"params.exclude {idle} matches none of the {len(matched)} files params.glob {glob!r} "
                         f"matches (whole member names, e.g. {matched[0]!r}); a pattern that leaves nothing out "
                         "is a mistake")
    kept = [n for n in matched if not any(fnmatchcase(n, e) for e in patterns)]
    if not kept:
        raise ValueError(f"params.exclude {patterns} leaves out all {len(matched)} files params.glob {glob!r} "
                         "matches")
    return kept


def _document(zf: ZipFile, names: list[str], coco: object, url: str) -> dict:
    """The COCO document in member `coco`."""
    if not isinstance(coco, str) or coco not in names:
        offer = [f"{n} ({zf.getinfo(n).file_size:,} B)" for n in names if n.lower().endswith(".json")]
        what = "params.coco is missing" if coco is None else f"params.coco {coco!r} is not a member of {url}"
        raise ValueError(f"{what}: it is the name of the zip member that holds the MS COCO JSON (images, "
                         f"annotations, categories) of the pictures. The zip's .json members: "
                         f"{_cut(offer) or 'none'}. The zip holds: {_folders(names)}")
    try:
        doc = json.loads(zf.read(coco).decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}::{coco}: not a UTF-8 JSON document: {e}") from None
    if not isinstance(doc, dict) or not all(isinstance(doc.get(k), list) for k in ("images", "annotations")):
        keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}::{coco}: not an MS COCO JSON (no `images` and `annotations` lists); it holds "
                         f"{str(keys)[:300]}")
    return doc


def _whole(value: object) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float)
                                                                        and value.is_integer())


def _entries(doc: dict, members: list[str], where: str) -> list[dict]:
    """The `images[]` entry of each member: the one whose `file_name` is the member's name or the end of its
    path (`file_name` 'a.jpg' or 'images/a.jpg' for the member 'set/images/a.jpg')."""
    by_name: dict[str, list[dict]] = {}
    for e in doc["images"]:
        if isinstance(e, dict) and isinstance(e.get("file_name"), str):
            by_name.setdefault(e["file_name"], []).append(e)
    found, lost, taken = [], [], {}
    for member in members:
        tail = member
        while tail not in by_name and "/" in tail:
            tail = tail.partition("/")[2]
        if tail not in by_name:
            lost.append(member)
            continue
        if len(by_name[tail]) > 1:
            raise ValueError(f"{where}: {len(by_name[tail])} images[] entries have file_name {tail!r}; which one "
                             f"is {member} cannot be told")
        if tail in taken:
            raise ValueError(f"{where}: the images[] entry {tail!r} is the only one for both {taken[tail]} and "
                             f"{member}; one array holds one folder of pictures, so narrow params.glob")
        taken[tail] = member
        entry = by_name[tail][0]
        if not (_whole(entry.get("id")) or isinstance(entry.get("id"), str)) or not all(
                _whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{where}: the images[] entry of {tail!r} has no id or no whole-number height and "
                             f"width: {str(entry)[:200]}")
        found.append(entry)
    if lost:
        raise ValueError(f"{where}: {len(lost)} of the {len(members)} files matched have no images[] entry "
                         f"({_cut(lost)}), so the file states neither their size nor whether they have boxes. Its "
                         f"{len(by_name)} file_name values are like {_cut(sorted(by_name)[:3])}; a member belongs "
                         "to the entry whose file_name is its name or the end of its path. Leave such files out "
                         "with params.exclude or a narrower params.glob")
    ids = Counter(e["id"] for e in found)
    if len(ids) != len(found):
        raise ValueError(f"{where}: images[] gives the id {ids.most_common(1)[0][0]!r} to several of the files "
                         "matched, so their annotations cannot be told apart")
    return found


def _pixels(start: float, length: float) -> tuple[int, int]:
    """The pixels [a, b) of an axis whose centres lie in [start, start + length); for a box that thin that it
    holds no centre, the one pixel under its middle."""
    a, b = math.ceil(start - 0.5), math.ceil(start + length - 0.5)
    if a >= b:
        a = math.floor(start + length / 2)
        b = a + 1
    return a, b


def _classes(doc: dict) -> dict[int, str]:
    """`categories[]` as id -> name, for the ids a semantic label can hold (positive whole numbers)."""
    cats = doc.get("categories") if isinstance(doc.get("categories"), list) else []
    return {int(c["id"]): str(c.get("name")) for c in cats
            if isinstance(c, dict) and _whole(c.get("id")) and c["id"] > 0}


def _boxes(doc: dict, entries: list[dict], offsets: list[tuple[int, int]], mode: str,
           where: str) -> tuple[list[list[Box]], np.dtype]:
    """Each picture's boxes in canvas pixels, largest first, and the dtype that holds their values."""
    classes = _classes(doc)
    offer = _cut([f"{i} {name}" for i, name in sorted(classes.items())]) or "none"
    slot = {e["id"]: k for k, e in enumerate(entries)}
    drawn: list[list[tuple[float, Box]]] = [[] for _ in entries]
    for n, a in enumerate(doc["annotations"]):
        image = a.get("image_id") if isinstance(a, dict) else None
        # an annotation of a picture that is not in this array (or of none) is not looked at, whatever it holds
        if not (_whole(image) or isinstance(image, str)) or image not in slot:
            continue
        k = slot[image]
        h, w = int(entries[k]["height"]), int(entries[k]["width"])
        what = f"{where}: annotation {a.get('id')!r} (annotations[{n}]) of {entries[k]['file_name']!r}"
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{what}: bbox is not a list of four numbers [x, y, width, height]: {str(bbox)[:80]}")
        if not (bbox[2] > 0 and bbox[3] > 0):
            raise ValueError(f"{what}: bbox {bbox} has no positive width and height; COCO's bbox is "
                             "[x, y, width, height]")
        (x0, x1), (y0, y1) = _pixels(bbox[0], bbox[2]), _pixels(bbox[1], bbox[3])
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)     # over the edge: cut to the picture
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{what}: bbox {bbox} lies outside its picture of {h}x{w} (height x width)")
        if mode == "instance":
            value = len(drawn[k]) + 1       # numbered in annotations[] order within the picture, from 1
        else:
            value = a.get("category_id")
            if not _whole(value) or value not in classes:
                raise ValueError(f"{what} has category_id {value!r}, which is not a positive id of categories[]; "
                                 f"a box without a class has no semantic value. categories[] offers: {offer}")
        top, left = offsets[k]
        drawn[k].append((bbox[2] * bbox[3], (y0 + top, x0 + left, y1 + top, x1 + left, int(value))))
    # sorted is stable: among boxes of one area the later one in annotations[] is painted last, on top
    boxes = [[box for _, box in sorted(plane, key=lambda t: -t[0])] for plane in drawn]
    if mode == "instance":
        return boxes, np.dtype("uint32")
    if max(classes, default=0) > 65535:
        raise ValueError(f"{where}: category id {max(classes)} does not fit uint16")
    return boxes, np.dtype("uint8" if max(classes, default=0) <= 255 else "uint16")


def _measured(members: list[str], sizes: list[tuple[int, int]]) -> tuple[tuple[int, int], str]:
    """The canvas that holds every picture, and what the pictures' sizes offer a binding that chooses one."""
    need = (max(h for h, _ in sizes), max(w for _, w in sizes))

    def top(axis: int) -> str:
        order = sorted(range(len(sizes)), key=lambda k: -sizes[k][axis])[:TOP]
        return ", ".join(f"{members[k].rpartition('/')[2]} {sizes[k][0]}x{sizes[k][1]}" for k in order)

    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * need[0] * need[1])
    return need, (f"the {len(sizes)} pictures matched are {min(h for h, _ in sizes)} to {need[0]} high and "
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
    canvas, mode = p.get("canvas"), p.get("boxes")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the pictures), got {mode!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    inner = _member(src.urls[0]) if len(src.urls) == 1 else None
    if len(src.urls) != 1 or (inner is not None and ("::" in inner or any(ch in inner for ch in "*?["))):
        raise ValueError(f"the binding gives one url, the zip that holds the pictures and the COCO JSON (got "
                         f"{list(src.urls)}); the pictures' pattern goes in params.glob and the JSON's member "
                         "name in params.coco")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    members = _pick(names, p.get("glob"), p.get("exclude"), url)
    doc = _document(zf, names, p.get("coco"), url)
    where = f"{url}::{p['coco']}"
    entries = _entries(doc, members, where)
    sizes = [(int(e["height"]), int(e["width"])) for e in entries]
    need, measured = _measured(members, sizes)
    hint = ("A few pictures much larger than the rest make every other plane mostly fill: leave them out with "
            "params.exclude and bind them as an array of their own")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {measured}. Give that as params.canvas. {hint}")
    ny, nx = int(canvas[0]), int(canvas[1])
    over = [f"{m.rpartition('/')[2]} {h}x{w}" for m, (h, w) in zip(members, sizes) if h > ny or w > nx]
    if over:
        raise ValueError(f"params.canvas {ny}x{nx} (height x width) is smaller than {len(over)} of the pictures "
                         f"({_cut(over)}); nothing is cropped: {measured}. {hint}")
    if mode is None:
        return _Pictures(zf, url, p["coco"], members, sizes, (ny, nx))
    offsets = [((ny - h) // 2, (nx - w) // 2) for h, w in sizes]
    boxes, dtype = _boxes(doc, entries, offsets, mode, where)
    return _Boxes(boxes, (ny, nx), dtype)
