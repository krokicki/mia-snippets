"""JPEG pictures of a few different sizes, members of one zip, with the polygon segmentations that one MS COCO
JSON in the same zip holds for them: the pictures of one size as one array, one picture per z plane with red,
green and blue as the c axis (`zcyx`, uint8), or, with `params.polygons`, each picture's polygons filled on the
same plane (`zyx`).

Nothing is padded, cropped or resampled. An array has one shape, so `params.size` (height, width) chooses the
pictures of that size among the ones `params.glob` matches, and a set of two sizes is bound as two arrays. A
picture's size is the one its `images[]` entry states: `open_array` reads the zip's directory and the COCO
member and no picture, the pictures and their polygons choose the same files by construction, and `read` checks
each JPEG it decodes against the size stated for it.

A ring's numbers `[x0, y0, x1, y1, ...]` are read as pixel positions, x the column and y the row, as the outline
of a mask is written (cv2.findContours): a pixel belongs to an annotation when the point (x, y) lies inside one
of its rings or on it.
"""
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import NamedTuple
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = ("instance", "semantic")
JPEG = b"\xff\xd8\xff"
BLOCK = 1 << 20     # `io` keeps a range-read file in blocks of this size
SHOWN = 12          # folders, files, sizes or classes an error lists before it is cut


class _Rings(NamedTuple):
    """The polygons of one picture: `xy` holds the points of all rings one after another, ring r has `size[r]`
    of them and belongs to annotation `ann[r]` (numbered from 0 in file order), which is painted `values[ann[r]]`."""
    values: np.ndarray      # (A,) the array's dtype
    ann: np.ndarray         # (R,) int64
    size: np.ndarray        # (R,) int64
    xy: np.ndarray          # (N, 2) float64: x, y


def _ranges(starts: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """starts[0], starts[0] + 1, ... (counts[0] numbers), then the same from every further start."""
    ends = np.cumsum(counts, dtype=np.int64)
    return np.arange(ends[-1] if len(ends) else 0, dtype=np.int64) + np.repeat(starts - (ends - counts), counts)


def _paint(rings: _Rings, grid: tuple[int, int], dtype: np.dtype) -> np.ndarray:
    """The annotations painted with their values on a (Y, X) grid, 0 elsewhere. Pixel (row y, column x) is in an
    annotation when the point (x, y) is inside one of its rings, each closed and filled by the even-odd rule, or
    on the ring. Where annotations overlap, the one covering fewer pixels is on top, of equals the later in the
    file."""
    ny, nx = grid
    out = np.zeros(grid, dtype)
    x, y = rings.xy[:, 0], rings.xy[:, 1]
    ends = np.cumsum(rings.size)
    after = np.arange(1, len(x) + 1)
    after[ends - 1] = ends - rings.size                 # each point's successor: a ring's last point closes it
    xb, yb = x[after], y[after]
    ring = np.repeat(np.arange(len(rings.size)), rings.size)    # the ring of a point and of the edge it starts
    # an edge crosses the rows r with min(ya, yb) <= r < max(ya, yb); those outside the grid are left out. The
    # crossing of an edge between whole-number points with a row it meets in a whole number is exact
    row0 = np.clip(np.ceil(np.minimum(y, yb)), 0, ny).astype(np.int64)
    row1 = np.clip(np.ceil(np.maximum(y, yb)), 0, ny).astype(np.int64)
    rows = np.maximum(row1 - row0, 0)
    edge = np.repeat(np.arange(len(x)), rows)           # one (edge, row) pair for every such crossing
    row = _ranges(row0, rows)
    cross = x[edge] + (xb[edge] - x[edge]) * (row - y[edge]) / (yb[edge] - y[edge])
    line = ring[edge] * ny + row
    order = np.lexsort((cross, line))
    cross, line = cross[order], line[order]
    # a closed ring crosses a row an even number of times: from left to right the first and second crossing, the
    # third and fourth, ... bound the pixels inside the ring, both ends included
    spans = [(line[0::2], np.ceil(cross[0::2]), np.floor(cross[1::2]))]
    # the rest of the ring itself: its edges that lie along a row, and its points (a point is the edge from x to
    # x here, which holds a pixel only when x is a whole number)
    on = (y == np.floor(y)) & (y >= 0) & (y < ny)
    flat = on & (y == yb)
    spans.append(((ring[flat] * ny + y[flat]).astype(np.int64), np.ceil(np.minimum(x, xb)[flat]),
                  np.floor(np.maximum(x, xb)[flat])))
    spans.append(((ring[on] * ny + y[on]).astype(np.int64), np.ceil(x[on]), np.floor(x[on])))
    line = np.concatenate([s[0] for s in spans])
    start = np.clip(np.concatenate([s[1] for s in spans]), 0, nx).astype(np.int64)
    stop = np.clip(np.concatenate([s[2] for s in spans]) + 1, 0, nx).astype(np.int64)
    run = np.maximum(stop - start, 0)
    pixel = _ranges(line % ny * nx + start, run)
    inside = np.unique(np.repeat(rings.ann[line // ny], run) * (ny * nx) + pixel)   # (annotation, pixel), once
    if not len(inside):
        return out
    ann, pixel = inside // (ny * nx), inside % (ny * nx)
    order = np.argsort(-np.bincount(ann, minlength=len(rings.values)), kind="stable")   # as they are painted
    rank = np.empty(len(order), np.int64)
    rank[order] = np.arange(len(order))
    top = np.sort(pixel * len(order) + rank[ann])       # per pixel, the annotation painted last comes last
    top = top[np.append(top[1:] // len(order) != top[:-1] // len(order), True)]
    out.reshape(-1)[top // len(order)] = rings.values[order[top % len(order)]]
    return out


class _Stack:
    """One picture per z plane; a read builds the planes it needs whole and keeps the last one."""
    access = "plane"            # the unit a read costs: one picture decoded, or one picture's polygons drawn
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's JFIF density is a print size

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(self.shape[0])[z])[inner])    # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[inner].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Stack):
    """The JPEGs as (3, Y, X) planes, c = R, G, B. A grey JPEG is R = G = B."""
    axes = "zcyx"
    dtype = np.dtype("uint8")

    def __init__(self, zf: ZipFile, url: str, coco: str, members: list[str], size: tuple[int, int]):
        super().__init__()
        self._zip, self._url, self._coco, self._members, self._size = zf, url, coco, members, size
        self.shape = (len(members), 3, *size)

    def _build(self, k: int) -> np.ndarray:
        name = f"{self._url}::{self._members[k]}"
        data = self._zip.read(self._members[k])     # zipfile inflates the member and checks its CRC
        if data[:3] != JPEG:
            raise ValueError(f"{name} is not a JPEG (starts {data[:8]!r})")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] != 3):
            raise ValueError(f"{name}: the JPEG decoded as {img.dtype} {img.shape}; this snippet reads 8-bit "
                             "grey (Y, X) and three-sample (Y, X, 3) JPEGs only")
        if img.shape[:2] != self._size:
            raise ValueError(f"{name}: the JPEG is {img.shape[0]}x{img.shape[1]} (height x width), but its "
                             f"images[] entry in {self._coco} states {self._size[0]}x{self._size[1]}; the "
                             "pictures of an array are chosen by the sizes the COCO file states and its polygons "
                             "are drawn on them, so the two must agree (an EXIF orientation is not applied to "
                             "the pixels)")
        if img.ndim == 2:                           # grey: the same value in R, G and B
            img = np.repeat(img[:, :, None], 3, axis=2)
        return np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Polygons(_Stack):
    """Each picture's polygons filled on its plane, 0 where none is."""
    axes = "zyx"

    def __init__(self, rings: list[_Rings], size: tuple[int, int], dtype: np.dtype):
        super().__init__()
        self._rings, self.dtype = rings, dtype
        self.shape = (len(rings), *size)

    def _build(self, k: int) -> np.ndarray:
        return _paint(self._rings[k], self.shape[1:], self.dtype)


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
    """What a zip offers a glob: its top folders with the number of files of each extension under them, largest
    first, and a pattern over the member names for the largest group of each."""
    found: dict[str, Counter] = {}
    for n in names:
        steps = n.split("/")
        folder = steps[0] if len(steps) > 1 else ""
        deeper = "*/" if len(steps) > 2 else ""
        ext = "." + steps[-1].rpartition(".")[2] if "." in steps[-1].strip(".") else ""
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            (ext or "(no extension)", f"{folder}/{deeper}*{ext}" if folder else f"*{ext}")] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    return _cut([f"{d} ({', '.join(f'{c} {e}' for (e, _), c in found[d].most_common(4))}; e.g. "
                 f"'{found[d].most_common(1)[0][0][1]}')" for d in order])


def _pick(names: list[str], glob: object, url: str) -> list[str]:
    """The members `glob` matches, sorted by name as strings."""
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*/*.jpg', got {glob!r}")
    matched = sorted(n for n in names if fnmatchcase(n, glob or ""))
    if not matched:
        what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob an fnmatch pattern over the member names for the JPEGs (`*` "
                         f"also crosses `/`), anchored at their folder. {url} holds: {_folders(names)}")
    return matched


def _document(zf: ZipFile, names: list[str], coco: object, url: str) -> dict:
    """The COCO document in member `coco`."""
    if not isinstance(coco, str) or coco not in names:
        offer = [f"{n} ({zf.getinfo(n).file_size:,} B)" for n in names if n.lower().endswith(".json")]
        what = "params.coco is missing" if coco is None else f"params.coco {coco!r} is not a member of {url}"
        raise ValueError(f"{what}: it is the name of the zip member that holds the MS COCO JSON (images, "
                         f"annotations, categories) of the pictures. The zip's .json members: "
                         f"{_cut(offer) or 'none'}. The zip holds: {_folders(names)}")
    try:
        doc = json.loads(zf.read(coco).decode("utf-8-sig"))     # zipfile inflates it and checks its CRC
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
    path (`file_name` 'a.jpg' or 'P1/a.jpg' for the member 'images/P1/a.jpg')."""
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
                             f"{member}: the file names pictures by the end of their path, and these two end "
                             "alike. Narrow params.glob to the pictures the file describes")
        taken[tail] = member
        entry = by_name[tail][0]
        if not (_whole(entry.get("id")) or isinstance(entry.get("id"), str)) or not all(
                _whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{where}: the images[] entry of {tail!r} has no id or no whole-number height and "
                             f"width: {str(entry)[:200]}")
        found.append(entry)
    if lost:
        raise ValueError(f"{where}: {len(lost)} of the {len(members)} files params.glob matches have no images[] "
                         f"entry ({_cut(lost)}), so the file states neither their size nor their polygons. Its "
                         f"{len(by_name)} file_name values are like {_cut(sorted(by_name)[:3])}; a member belongs "
                         "to the entry whose file_name is its name or the end of its path. Narrow params.glob to "
                         "the pictures the file describes")
    ids = Counter(e["id"] for e in found)
    if len(ids) != len(found):
        raise ValueError(f"{where}: images[] gives the id {ids.most_common(1)[0][0]!r} to several of the files "
                         "matched, so their annotations cannot be told apart")
    return found


def _classes(doc: dict) -> dict[int, str]:
    """`categories[]` as id -> name, for the ids a semantic label can hold (positive whole numbers)."""
    cats = doc.get("categories") if isinstance(doc.get("categories"), list) else []
    return {int(c["id"]): str(c.get("name")) for c in cats
            if isinstance(c, dict) and _whole(c.get("id")) and c["id"] > 0}


def _rings(doc: dict, entries: list[dict], mode: str, where: str) -> tuple[list[_Rings], np.dtype]:
    """Each picture's polygons, checked, and the dtype that holds their values."""
    classes = _classes(doc)
    offer = _cut([f"{i} {name}" for i, name in sorted(classes.items())]) or "none"
    slot = {e["id"]: k for k, e in enumerate(entries)}
    values: list[list[int]] = [[] for _ in entries]
    owner: list[list[int]] = [[] for _ in entries]          # per ring, its annotation's number from 0
    points: list[list[np.ndarray]] = [[] for _ in entries]
    for n, a in enumerate(doc["annotations"]):
        image = a.get("image_id") if isinstance(a, dict) else None
        # an annotation of a picture that is not in this array (or of none) is not looked at, whatever it holds
        if not (_whole(image) or isinstance(image, str)) or image not in slot:
            continue
        k = slot[image]
        h, w = int(entries[k]["height"]), int(entries[k]["width"])
        what = f"{where}: annotation {a.get('id')!r} (annotations[{n}]) of {entries[k]['file_name']!r}"
        seg = a.get("segmentation")
        if isinstance(seg, dict):
            raise ValueError(f"{what}: the segmentation is a run-length mask (RLE, keys {sorted(seg)}), not "
                             "polygons; this snippet reads polygon segmentations only")
        if not isinstance(seg, list) or not seg:
            raise ValueError(f"{what}: no polygon in `segmentation` ({str(seg)[:80]}); a box-only annotation is "
                             "not a segmentation and this snippet does not fill boxes")
        if mode == "instance":
            value = len(values[k]) + 1      # numbered in annotations[] order within the picture, from 1
        else:
            value = a.get("category_id")
            if not _whole(value) or value not in classes:
                raise ValueError(f"{what} has category_id {value!r}, which is not a positive id of categories[]; "
                                 f"a polygon without a class has no semantic value. categories[] offers: {offer}")
        low, high = [math.inf, math.inf], [-math.inf, -math.inf]
        for ring in seg:
            if not (isinstance(ring, list) and len(ring) >= 6 and len(ring) % 2 == 0 and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in ring)):
                raise ValueError(f"{what}: a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more "
                                 f"points of finite numbers, got {str(ring)[:80]}")
            xy = np.array(ring, np.float64).reshape(-1, 2)
            low, high = np.minimum(low, xy.min(axis=0)), np.maximum(high, xy.max(axis=0))
            owner[k].append(len(values[k]))
            points[k].append(xy)
        if high[0] < 0 or high[1] < 0 or low[0] > w - 1 or low[1] > h - 1:
            raise ValueError(f"{what} spans x {low[0]:g}..{high[0]:g}, y {low[1]:g}..{high[1]:g}, wholly outside "
                             f"its picture of {h}x{w} (height x width) as the file states it; is this the "
                             "picture the polygons were drawn on?")
        values[k].append(int(value))
    most = max((len(v) for v in values), default=0) if mode == "instance" else max(classes, default=0)
    if most > 65535:
        raise ValueError(f"{where}: " + (f"a picture has {most} annotations" if mode == "instance" else
                                         f"categories[] has the id {most}") + ", which does not fit uint16")
    dtype = np.dtype("uint8" if mode == "semantic" and most <= 255 else "uint16")
    return [_Rings(np.array(values[k], dtype), np.array(owner[k], np.int64),
                   np.array([len(xy) for xy in points[k]], np.int64),
                   np.concatenate(points[k]) if points[k] else np.zeros((0, 2), np.float64))
            for k in range(len(entries))], dtype


def _member(url: str) -> str | None:
    """The part of a url after its first `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, mode = p.get("size"), p.get("polygons")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.polygons must be one of {MODES} (the array is then the polygons; leave it out "
                         f"for the pictures), got {mode!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(_whole(v) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    inner = _member(src.urls[0]) if len(src.urls) == 1 else None
    if len(src.urls) != 1 or (inner is not None and ("::" in inner or any(ch in inner for ch in "*?["))):
        raise ValueError(f"the binding gives one url, the zip that holds the pictures and the COCO JSON (got "
                         f"{list(src.urls)}); the pictures' pattern goes in params.glob and the JSON's member "
                         "name in params.coco")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    members = _pick(names, p.get("glob"), url)
    doc = _document(zf, names, p.get("coco"), url)
    where = f"{url}::{p['coco']}"
    entries = _entries(doc, members, where)
    sizes = [(int(e["height"]), int(e["width"])) for e in entries]
    first: dict[tuple[int, int], str] = {}
    for member, s in zip(members, sizes):
        first.setdefault(s, member)
    count = Counter(sizes)
    stated = (f"the {len(members)} files params.glob matches have {len(count)} "
              f"size{'s' if len(count) > 1 else ''} by their images[] entries, [height, width]: "
              + _cut([f"[{h}, {w}] {n} file{'s' if n > 1 else ''} (the first: {first[(h, w)]})"
                      for (h, w), n in count.most_common()]))
    if size is None and len(count) > 1:
        raise ValueError(f"params.size is missing: {stated}. An array has one shape and this snippet neither "
                         "pads nor resamples: bind the pictures of each size as an array of their own, with "
                         "params.size [height, width], and their polygons with the same size")
    chosen = (int(size[0]), int(size[1])) if size is not None else sizes[0]
    if chosen not in count:
        raise ValueError(f"params.size {list(chosen)} is the size of none of them: {stated}")
    kept = [k for k, s in enumerate(sizes) if s == chosen]
    if mode is None:
        return _Pictures(zf, url, p["coco"], [members[k] for k in kept], chosen)
    rings, dtype = _rings(doc, [entries[k] for k in kept], mode, where)
    return _Polygons(rings, chosen, dtype)
