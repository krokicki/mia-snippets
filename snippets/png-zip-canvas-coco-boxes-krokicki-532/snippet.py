"""PNG pictures of differing height and width, members of a zip, with the bounding boxes that the MS COCO JSON
files beside them hold (one per folder of pictures, as Label Studio exports them): one picture per z plane with
red, green and blue as the c axis (`zcyx`, uint8), or, with `params.boxes`, each picture's `bbox` annotations as
filled boxes on the same plane (`zyx`).

An array has one shape, so every plane is `params.canvas` (height, width). A picture's pixels sit unchanged in
the centre of its plane, its boxes are moved by the same offset, and the rest of the plane is 0. Nothing is
cropped or resampled.

The urls name the pictures (`.png`) and the COCO files (`.json`), each as a file or as a glob. A picture's
COCO file is the one in the nearest folder above it, and its `images[]` entry there is the one whose
`file_name` ends in the picture's file name, the folders of `file_name` being the annotation tool's own
(`..\\..\\label-studio\\media\\upload\\15\\67d3979d-01.png`). A picture's height and width are the ones its
entry states, so `open_array` reads the COCO files and no picture; `read` decodes the pictures it is asked for
and checks each against that size.
"""
import json
import math
import re
from collections import Counter

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
ALPHA_MODES = ("drop", "channel")
PNG = b"\x89PNG\r\n\x1a\n"
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey with alpha", 6: "RGBA"}    # the IHDR colour types read; 3 is a palette
SHOWN = 12          # folders, files or classes an error lists before it is cut
TOP = 3             # the largest pictures and the commonest sizes an error names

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
    voxel_size_nm = None        # COCO states no pixel size and these PNGs carry no pHYs calibration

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


def _bytes(io: IO, url: str) -> bytes:
    """A file whole: by range where it can be read so (a stored zip member, a plain url), else staged (a
    deflated member comes as one request and is checked against the zip's CRC)."""
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


class _Pictures(_Stack):
    """The PNGs as (C, Y, X) planes: c = R, G, B, and the alpha sample as a fourth with `alpha: channel`. A grey
    PNG is R = G = B."""
    axes = "zcyx"
    dtype = np.dtype("uint8")

    def __init__(self, io: IO, urls: list[str], sizes: list[tuple[int, int]], stated: list[str],
                 canvas: tuple[int, int], alpha: str | None):
        self._io, self._urls, self._sizes, self._stated, self._alpha = io, urls, sizes, stated, alpha
        self.shape = (len(urls), 4 if alpha == "channel" else 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last picture decoded, for its other c planes

    def _picture(self, k: int) -> np.ndarray:
        """Picture k as (h, w, C) with C = 3 (R, G, B) or 4 (and alpha)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name, data = self._urls[k], _bytes(self._io, self._urls[k])
        if data[:8] != PNG or data[12:16] != b"IHDR" or len(data) < 33:
            raise ValueError(f"{name} is not a PNG (starts {data[:8]!r})")
        w, h, depth, kind = (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24],
                             data[25])
        if depth != 8 or kind not in PNG_KINDS:
            what = "palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
            raise ValueError(f"{name}: a {depth}-bit {what} PNG; this snippet reads 8-bit grey, RGB, grey with "
                             "alpha and RGBA PNGs only")
        if (h, w) != self._sizes[k]:
            raise ValueError(f"{name}: the PNG is {h}x{w} (height x width), but its images[] entry in "
                             f"{self._stated[k]} states {self._sizes[k][0]}x{self._sizes[k][1]}; the planes and "
                             "the boxes are placed by the COCO file's sizes, so the two must agree")
        img = np.asarray(imagecodecs.png_decode(data))
        if img.ndim == 2:
            img = img[:, :, None]
        if img.dtype != self.dtype or img.ndim != 3 or img.shape[:2] != (h, w) or img.shape[2] not in (1, 2, 3, 4):
            raise ValueError(f"{name}: the PNG decoded as {img.dtype} {img.shape}, not as its header states")
        colour = img[:, :, :-1] if img.shape[2] in (2, 4) else img      # 2 and 4 samples: the last is alpha
        if colour.shape[2] == 1:                                        # grey: the same value in R, G and B
            colour = np.repeat(colour, 3, axis=2)
        if img.shape[2] in (2, 4) and self._alpha is None:
            a = img[:, :, -1]
            if a.min() < 255:
                clear = a == 0
                hidden = ("the colour samples are 0 wherever alpha is 0" if not colour[clear].any() else
                          "there are colour samples above 0 where alpha is 0") if clear.any() else ""
                raise ValueError(
                    f"{name}: the PNG's alpha is not 255 everywhere: it is 0 on {clear.mean():.1%} of the pixels, "
                    f"1 to 254 on {((a > 0) & (a < 255)).mean():.1%} and 255 on {(a == 255).mean():.1%}"
                    f"{'; ' + hidden if hidden else ''}. Say what becomes of it with params.alpha: 'drop' reads "
                    "R, G, B as stored and leaves alpha out (c = 3), 'channel' gives alpha as a fourth c plane "
                    "(c = 4). Nothing is blended in either")
        if self._alpha == "channel":
            a = img[:, :, -1:] if img.shape[2] in (2, 4) else np.full((h, w, 1), 255, self.dtype)
            colour = np.concatenate([colour, a], axis=2)
        self._last = (k, np.ascontiguousarray(colour))
        return self._last[1]

    def _region(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        _, nc, ny, nx = self.shape
        c0, c1, ci = _span(region.get("c", slice(None)), nc)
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


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _folder(url: str) -> str:
    """The url up to its file name: through the last `/`, or through `::` for a member at a zip's top level."""
    return url[:max(url.rfind("/"), url.rfind("::") + 1) + 1]


def _container(url: str) -> str | None:
    """The zip of a member url (the part before its last `::`), or None for a plain url."""
    at = url.rfind("::")
    return url[:at] if at > url.find("://") else None


def _folders(names: list[str]) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in names:
        if n.endswith("/"):
            continue
        folder, _, file = n.rpartition("/")
        found.setdefault(folder + "/" if folder else "(top level)", Counter())[
            "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    return _cut([f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order])


def _offer(urls: list[str], io: IO) -> str:
    """What the zips named in `urls` hold, for an error about urls that do not give the files needed."""
    said = []
    for z in list(dict.fromkeys(c for c in map(_container, urls) if c is not None))[:2]:
        names = io.list(z)
        said.append(f"{z} holds: {_folders(names)}. Its .json members: "
                    f"{_cut(sorted(n for n in names if n.lower().endswith('.json'))) or 'none'}.")
    return " ".join(said)


def _expand(io: IO, url: str) -> list[str]:
    """`io.expand`, for a zip on a server without Range too: that zip is staged whole and its members are then
    read from the staged file."""
    try:
        return io.expand(url)
    except NeedsFetch:
        container = _container(url)
        if container is None:
            raise
        io.fetch(container)
        return io.expand(url)


def _files(src: Source, io: IO) -> tuple[list[str], list[str]]:
    """The urls expanded, as (pictures, COCO files), each sorted as strings."""
    urls = list(src.urls)
    need = ("the urls name the pictures and their COCO files, each as a file or as a glob: "
            "'<zip url>::<folder>/*/images/*.png' and '<zip url>::<folder>/*/result.json'")
    found: list[str] = []
    for url in urls:
        try:
            found += _expand(io, url)
        except ValueError as e:     # a glob that matches nothing
            raise ValueError(f"{e}; {need}. {_offer([url], io)}") from None
    pictures = sorted({u for u in found if u.lower().endswith(".png")})
    cocos = sorted({u for u in found if u.lower().endswith(".json")})
    other = [u for u in found if not u.lower().endswith((".png", ".json"))]
    if other or not pictures or not cocos:
        what = (f"{len(other)} of the files the urls name are neither .png nor .json ({_cut(other)})" if other
                else f"the urls name {len(pictures)} .png pictures and {len(cocos)} .json COCO files")
        raise ValueError(f"{what}; {need}. {_offer(urls, io)}")
    return pictures, cocos


def _document(io: IO, url: str) -> dict:
    """The COCO document at `url`."""
    try:
        doc = json.loads(_bytes(io, url).decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document: {e}") from None
    if not isinstance(doc, dict) or not all(isinstance(doc.get(k), list) for k in ("images", "annotations")):
        keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url}: not an MS COCO JSON (no `images` and `annotations` lists); it holds "
                         f"{str(keys)[:300]}")
    return doc


def _whole(value: object) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)) or (isinstance(value, float)
                                                                        and value.is_integer())


def _last_step(file_name: str) -> str:
    """The file name a COCO `file_name` ends in; its folders are separated by `/` or by `\\`."""
    return re.split(r"[\\/]", file_name)[-1]


def _entries(pictures: list[str], cocos: list[str], docs: dict[str, dict]) -> list[tuple[str, dict]]:
    """Each picture's (COCO file, `images[]` entry): the entry whose `file_name` ends in the picture's file
    name, in the COCO file(s) of the nearest folder above the picture."""
    by_name: dict[str, dict[str, list[dict]]] = {}
    for coco in cocos:
        names = by_name[coco] = {}
        for e in docs[coco]["images"]:
            if isinstance(e, dict) and isinstance(e.get("file_name"), str):
                names.setdefault(_last_step(e["file_name"]), []).append(e)
    found: list[tuple[str, dict]] = []
    lost, orphans = [], []
    for picture in pictures:
        folder, name = _folder(picture), picture[len(_folder(picture)):]
        above = [c for c in cocos if folder.startswith(_folder(c))]
        if not above:
            orphans.append(picture)
            continue
        depth = max(len(_folder(c)) for c in above)
        hits = [(c, e) for c in above if len(_folder(c)) == depth for e in by_name[c].get(name, [])]
        if len(hits) > 1:
            raise ValueError(f"{picture}: {len(hits)} images[] entries of {sorted({c for c, _ in hits})} have a "
                             f"file_name that ends in {name!r}; which one is this picture cannot be told")
        if not hits:
            lost.append((picture, [c for c in above if len(_folder(c)) == depth][0]))
            continue
        coco, entry = hits[0]
        if not (_whole(entry.get("id")) or isinstance(entry.get("id"), str)) or not all(
                _whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{coco}: the images[] entry of {name!r} has no id or no whole-number height and "
                             f"width: {str(entry)[:200]}")
        found.append((coco, entry))
    if orphans:
        raise ValueError(f"{len(orphans)} of the {len(pictures)} pictures have no COCO file in their folder or in "
                         f"a folder above it ({_cut(orphans)}); the COCO files named are {_cut(cocos)}. A "
                         "picture's COCO file is the .json of the urls in the nearest folder above it")
    if lost:
        coco = lost[0][1]
        raise ValueError(f"{len(lost)} of the {len(pictures)} pictures have no images[] entry in their COCO file "
                         f"({_cut([p for p, _ in lost])}), so nothing states their size or their boxes. A picture "
                         "belongs to the entry whose file_name ends in its file name (after the last / or \\); "
                         f"{coco} lists {len(docs[coco]['images'])} images, with file_name like "
                         f"{[str(e.get('file_name'))[:120] for e in docs[coco]['images'][:2] if isinstance(e, dict)]}"
                         ". Leave such pictures out of the urls")
    ids = Counter((coco, entry["id"]) for coco, entry in found)
    if len(ids) != len(found):
        coco, twice = ids.most_common(1)[0][0]
        raise ValueError(f"{coco}: images[] gives the id {twice!r} to several of the pictures, so their "
                         "annotations cannot be told apart")
    return found


def _pixels(start: float, length: float) -> tuple[int, int]:
    """The pixels [a, b) of an axis whose centres lie in [start, start + length); for a box that thin that it
    holds no centre, the one pixel under its middle."""
    a, b = math.ceil(start - 0.5), math.ceil(start + length - 0.5)
    if a >= b:
        a = math.floor(start + length / 2)
        b = a + 1
    return a, b


def _categories(doc: dict) -> dict[object, str]:
    """`categories[]` as id -> name. An id may be 0, as Label Studio numbers its labels."""
    cats = doc.get("categories") if isinstance(doc.get("categories"), list) else []
    return {(int(c["id"]) if _whole(c["id"]) else c["id"]): c["name"] for c in cats
            if isinstance(c, dict) and (_whole(c.get("id")) or isinstance(c.get("id"), str))
            and isinstance(c.get("name"), str)}


def _category(a: dict, names: dict[object, str], what: str) -> str:
    """The name of an annotation's category in its own file's `categories[]`."""
    value = a.get("category_id")
    key = int(value) if _whole(value) else value
    if not (_whole(value) or isinstance(value, str)) or key not in names:
        raise ValueError(f"{what} has category_id {value!r}, which is not an id of its file's categories[] "
                         f"({_cut([f'{i} {n}' for i, n in names.items()]) or 'none'})")
    return names[key]


def _classes_offered(found: list[tuple[str, dict]], docs: dict[str, dict]) -> str:
    """The category names the COCO files offer `params.classes`, with their ids and the number of boxes each
    has on the array's pictures."""
    ids: dict[str, set] = {}
    count: Counter = Counter()
    kept = {(coco, entry["id"]) for coco, entry in found}
    for coco in dict.fromkeys(c for c, _ in found):
        names = _categories(docs[coco])
        for i, name in names.items():
            ids.setdefault(name, set()).add(i)
        for a in docs[coco]["annotations"]:
            if isinstance(a, dict) and isinstance(a.get("image_id"), (int, float, str)) and (
                    coco, a["image_id"]) in kept and a.get("category_id") in names:
                count[names[a["category_id"]]] += 1
    return _cut([f"{name!r} (id {', '.join(map(str, sorted(i, key=str)))}; boxes: {count[name]:,})"
                 for name, i in ids.items()]) or "none"


def _boxes(found: list[tuple[str, dict]], docs: dict[str, dict], offsets: list[tuple[int, int]], mode: str,
           classes: list[str] | None) -> tuple[list[list[Box]], np.dtype]:
    """Each picture's boxes in canvas pixels, largest first, and the dtype that holds their values."""
    slot = {(coco, entry["id"]): k for k, (coco, entry) in enumerate(found)}
    value_of = {name: n + 1 for n, name in enumerate(classes or [])}
    drawn: list[list[tuple[float, Box]]] = [[] for _ in found]
    for coco in dict.fromkeys(c for c, _ in found):
        names = _categories(docs[coco])
        for n, a in enumerate(docs[coco]["annotations"]):
            image = a.get("image_id") if isinstance(a, dict) else None
            # an annotation of a picture that is not in this array (or of none) is not looked at
            if not (_whole(image) or isinstance(image, str)) or (coco, image) not in slot:
                continue
            k = slot[(coco, image)]
            entry = found[k][1]
            h, w = int(entry["height"]), int(entry["width"])
            what = f"{coco}: annotation {a.get('id')!r} (annotations[{n}]) of {_last_step(entry['file_name'])!r}"
            if classes is not None:
                name = _category(a, names, what)
                if name not in value_of:        # a class this array does not hold
                    continue
            bbox = a.get("bbox")
            if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
                raise ValueError(f"{what}: bbox is not a list of four numbers [x, y, width, height]: "
                                 f"{str(bbox)[:80]}")
            if not (bbox[2] > 0 and bbox[3] > 0):
                raise ValueError(f"{what}: bbox {bbox} has no positive width and height; COCO's bbox is "
                                 "[x, y, width, height]")
            (x0, x1), (y0, y1) = _pixels(bbox[0], bbox[2]), _pixels(bbox[1], bbox[3])
            x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)     # over the edge: cut to the picture
            if x0 >= x1 or y0 >= y1:
                raise ValueError(f"{what}: bbox {bbox} lies outside its picture of {h}x{w} (height x width)")
            # instance: numbered within the picture, from 1, in annotations[] order, among the boxes kept
            value = len(drawn[k]) + 1 if mode == "instance" else value_of[name]
            top, left = offsets[k]
            drawn[k].append((bbox[2] * bbox[3], (y0 + top, x0 + left, y1 + top, x1 + left, value)))
    # sorted is stable: among boxes of one area the later one in annotations[] is painted last, on top
    boxes = [[box for _, box in sorted(plane, key=lambda t: -t[0])] for plane in drawn]
    if mode == "instance":
        return boxes, np.dtype("uint32")
    return boxes, np.dtype("uint8" if len(value_of) <= 255 else "uint16")


def _measured(pictures: list[str], sizes: list[tuple[int, int]]) -> tuple[tuple[int, int], str]:
    """The canvas that holds every picture, and what the pictures' sizes offer a binding that chooses one."""
    need = (max(h for h, _ in sizes), max(w for _, w in sizes))

    def fill(canvas: tuple[int, int], held: list[tuple[int, int]]) -> str:
        return f"{1 - sum(h * w for h, w in held) / (len(held) * canvas[0] * canvas[1]):.1%}"

    largest = sorted(range(len(sizes)), key=lambda k: (-sizes[k][0] * sizes[k][1], k))[:TOP]
    common = Counter(sizes).most_common(TOP)
    text = (f"the {len(sizes)} pictures are {min(h for h, _ in sizes)} to {need[0]} high and "
            f"{min(w for _, w in sizes)} to {need[1]} wide by their images[] entries ({len(set(sizes))} different "
            f"sizes, height x width; the commonest, with the number of pictures: {', '.join(f'{h}x{w} ({c})' for (h, w), c in common)}"
            f"; the largest: "
            f"{', '.join(f'{pictures[k][len(_folder(pictures[k])):]} {sizes[k][0]}x{sizes[k][1]}' for k in largest)}"
            f"), so the canvas that holds them all is [{need[0]}, {need[1]}], and {fill(need, sizes)} of that "
            "array would be fill")
    usual = common[0][0]
    within = [s for s in sizes if s[0] <= usual[0] and s[1] <= usual[1]]
    if usual != need and len(within) < len(sizes):
        text += (f"; a canvas of the commonest size [{usual[0]}, {usual[1]}] holds {len(within)} of them with "
                 f"{fill(usual, within)} fill, and the other {len(sizes) - len(within)} are larger")
    return need, text


def _pair(value: object, key: str) -> tuple[int, int] | None:
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 2 and all(_whole(v) and v > 0 for v in value)):
        raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    return int(value[0]), int(value[1])


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, alpha, classes, leave_out = p.get("boxes"), p.get("alpha"), p.get("classes"), p.get("leave_out_larger")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the pictures), got {mode!r}")
    if alpha is not None and alpha not in ALPHA_MODES:
        raise ValueError(f"params.alpha must be one of {ALPHA_MODES}, got {alpha!r}")
    if leave_out is not None and not isinstance(leave_out, bool):
        raise ValueError(f"params.leave_out_larger must be true or false, got {leave_out!r}")
    if classes is not None and (mode is None or not isinstance(classes, list) or not classes
                                or not all(isinstance(c, str) and c for c in classes)
                                or len(set(classes)) != len(classes)):
        raise ValueError("params.classes is a list of different category names and goes with params.boxes, got "
                         f"{classes!r}" + ("" if mode else " without params.boxes"))
    canvas, beyond = _pair(p.get("canvas"), "canvas"), _pair(p.get("larger_than"), "larger_than")
    pictures, cocos = _files(src, io)
    docs = {coco: _document(io, coco) for coco in cocos}
    found = _entries(pictures, cocos, docs)
    sizes = [(int(e["height"]), int(e["width"])) for _, e in found]
    hint = ("Pictures much larger than the rest make every other plane mostly fill: give the canvas of the rest "
            "with params.leave_out_larger true, and bind the larger ones as a second array with that canvas as "
            "its params.larger_than")
    _, measured = _measured(pictures, sizes)
    if beyond is not None:      # only the pictures that do not fit a canvas of `larger_than`
        keep = [k for k, (h, w) in enumerate(sizes) if h > beyond[0] or w > beyond[1]]
        if not keep:
            raise ValueError(f"params.larger_than {list(beyond)} leaves no picture: none is higher than "
                             f"{beyond[0]} or wider than {beyond[1]}; {measured}")
        pictures, found, sizes = ([pictures[k] for k in keep], [found[k] for k in keep],
                                  [sizes[k] for k in keep])
        _, measured = _measured(pictures, sizes)
        measured = f"with params.larger_than {list(beyond)}, {measured}"
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {measured}. Give params.canvas [height, width]. {hint}")
    ny, nx = canvas
    over = [k for k, (h, w) in enumerate(sizes) if h > ny or w > nx]
    if over and not leave_out:
        names = [f"{pictures[k][len(_folder(pictures[k])):]} {sizes[k][0]}x{sizes[k][1]}" for k in over]
        raise ValueError(f"params.canvas {ny}x{nx} (height x width) is smaller than {len(over)} of the pictures "
                         f"({_cut(names)}); nothing is cropped: {measured}. {hint}")
    if over:
        keep = [k for k in range(len(sizes)) if k not in set(over)]
        if not keep:
            raise ValueError(f"params.canvas {ny}x{nx} (height x width) with params.leave_out_larger leaves no "
                             f"picture: {measured}")
        pictures, found, sizes = ([pictures[k] for k in keep], [found[k] for k in keep],
                                  [sizes[k] for k in keep])
    if mode is None:
        return _Pictures(io, pictures, sizes, [coco for coco, _ in found], (ny, nx), alpha)
    if alpha is not None:
        raise ValueError("params.alpha is about the pictures; an array with params.boxes reads none")
    if classes is None and mode == "semantic":
        raise ValueError("params.boxes 'semantic' needs params.classes, the category names the array holds: a "
                         "box is filled with the 1-based place of its category in that list. The COCO files "
                         f"offer: {_classes_offered(found, docs)}")
    if classes is not None:
        known = {name for coco in dict.fromkeys(c for c, _ in found) for name in _categories(docs[coco]).values()}
        unknown = [c for c in classes if c not in known]
        if unknown:
            raise ValueError(f"params.classes names {unknown}, which no categories[] of the COCO files holds. "
                             f"They offer: {_classes_offered(found, docs)}")
    offsets = [((ny - h) // 2, (nx - w) // 2) for h, w in sizes]
    boxes, dtype = _boxes(found, docs, offsets, mode, classes)
    return _Boxes(boxes, (ny, nx), dtype)
