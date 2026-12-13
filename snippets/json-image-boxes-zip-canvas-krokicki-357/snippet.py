"""Boxes that a zip states per picture, in one small JSON of the picture's name
(`{"image": "<name>.jpg|.png", "width": W, "height": H, "instances": [{"class_id": 1, "class_name": "arbuscule",
"bbox": [x0, y0, x1, y1]}, ...]}`, corners in the picture's pixels), painted as a label: one z plane per picture
(`zyx`, uint16, 0 where no box is).

This snippet reads no picture. Its planes are the planes of the array that a picture snippet makes of the same
zip (`jpeg-png-zip-canvas-glob-krokicki-65`, `jpeg-png-zip-rgb-glob`): `params.glob` picks the pictures, and the
members it matches, sorted by name as strings, are the z planes; `params.annotations` picks the JSONs, and a
picture's JSON is the one of its file name (folder and extension apart). Every plane is `params.canvas` (height,
width), and the boxes of a picture of h x w pixels are moved to where that picture sits on a canvas plane: its
centre, rows from `(height - h) // 2` and columns from `(width - w) // 2`. Without a canvas every picture must
have one size, and the planes have it.

`open_array` reads the zip's directory and the JSONs of the matched pictures. `read` paints the region it is
asked for from the boxes in memory. Before the first read of a plane that has boxes it reads the header of the
plane's picture (the start of one zip member) and raises unless the picture is as high and wide as its JSON
says: a JSON that states another size describes another frame (a resized copy, a window of the picture), and
its boxes have no place on the picture.
"""
import json
import math
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ID_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 30                  # folders, names, sizes or classes listed in an error before it is cut
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16              # bytes of a JPEG read first for its frame header
FORM = ('this snippet reads a JSON object {"image": the picture\'s file name, "width", "height" (of the picture, '
        'whole numbers), "instances": [{"class_id": a whole number from 1, "class_name", "bbox": [x0, y0, x1, y1]}]}')

# rows [y0, y1) and columns [x0, x1) of the picture that a box covers, its class id, its number in its JSON (from
# 1), and its area as its corners give it
Box = tuple[int, int, int, int, int, int, float]
# of one JSON: (height, width) as stated, and its boxes in file order
Annotation = tuple[tuple[int, int], list[Box]]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range (in the 1 MiB blocks `io` keeps) when it can be, else staged whole (a
    deflated zip inside a zip, a server without Range)."""
    try:
        f = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; buffered, they are few reads of io's blocks
    return ZipFile(f if isinstance(f, BufferedReader) else BufferedReader(f, 1 << 16))


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/images/t_01.png` and `a/annotations/t_01.json`
    both give t_01."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _matches(names: list[str], pattern: object, param: str, what: str, url: str) -> list[str]:
    """The members `pattern` matches, sorted by name as strings. A missing pattern and one that matches nothing
    raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names)}")
    found = sorted(n for n in names if fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return found


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _whole(value: object) -> bool:
    return _number(value) and float(value).is_integer() and value > 0


def _annotation(data: bytes, name: str, picture: str) -> tuple[Annotation, dict[int, str]]:
    """One JSON: the (height, width) it states, its boxes in file order, and the name it gives each class id.

    `bbox` is [x0, y0, x1, y1], the corners of a rectangle in picture coordinates where pixel (row y, column x)
    is the square [x, x + 1) x [y, y + 1). The box covers the pixels whose centre lies in [x0, x1) x [y0, y1):
    for corners that are whole numbers, columns x0 .. x1 - 1 and rows y0 .. y1 - 1. A box is cut to the stated
    width and height; one that keeps no pixel raises."""
    try:
        doc = json.loads(data)
    except ValueError as e:     # JSONDecodeError and UnicodeDecodeError
        raise ValueError(f"{name}: not a JSON file ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: a JSON {type(doc).__name__}; {FORM}")
    image, instances = doc.get("image"), doc.get("instances")
    if (not _whole(doc.get("height")) or not _whole(doc.get("width")) or not isinstance(instances, list)
            or not isinstance(image, str)):
        raise ValueError(f"{name}: {FORM}; this file has the keys {_cut(sorted(map(str, doc)))}")
    if image.rpartition("/")[2] != picture.rpartition("/")[2]:
        raise ValueError(f"{name}: its `image` is {image!r}, but the picture of its name that params.glob matches "
                         f"is {picture}; a JSON is paired with its picture by file name")
    ny, nx = int(doc["height"]), int(doc["width"])
    boxes: list[Box] = []
    classes: dict[int, str] = {}
    for n, inst in enumerate(instances, 1):
        cid, cname, bbox = ((inst.get("class_id"), inst.get("class_name"), inst.get("bbox"))
                            if isinstance(inst, dict) else (None, None, None))
        if not _whole(cid) or cid > 65535 or not isinstance(cname, str) or not cname:
            raise ValueError(f"{name}: instance {n} lacks a `class_id` (a whole number, 1 to 65535) or a "
                             f"`class_name` (text): {str(inst)[:160]}")
        if classes.setdefault(int(cid), cname) != cname:
            raise ValueError(f"{name}: class_id {cid} is named both {classes[int(cid)]!r} and {cname!r}")
        if not (isinstance(bbox, list) and len(bbox) == 4 and all(_number(v) for v in bbox)):
            raise ValueError(f"{name}: instance {n} ({cname!r}) has no `bbox` of four numbers [x0, y0, x1, y1]: "
                             f"{str(bbox)[:120]}")
        xmin, ymin, xmax, ymax = bbox
        x0, y0 = max(math.ceil(xmin - 0.5), 0), max(math.ceil(ymin - 0.5), 0)
        x1, y1 = min(math.ceil(xmax - 0.5), nx), min(math.ceil(ymax - 0.5), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{name}: instance {n} ({cname!r}, bbox {bbox}) is empty or lies outside the "
                             f"{ny}x{nx} (height x width) the JSON states; bbox is read as [x0, y0, x1, y1]")
        boxes.append((y0, y1, x0, x1, int(cid), n, (xmax - xmin) * (ymax - ymin)))
    return ((ny, nx), boxes), classes


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _picture_size(z: ZipFile, member: str, name: str) -> tuple[int, int]:
    """(height, width) that the header of a JPEG or PNG member states, the format told by the first bytes. The
    start of the member is read (and inflated), not the member."""
    with z.open(member) as f:
        data = f.read(32)       # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            return height, width
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r}); params.glob must match "
                             "the pictures only")
        data += f.read(HEAD)    # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_size(data)
            if size is None:    # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_size(data + f.read())
        except ValueError as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _span(sel: int | slice, n: int) -> tuple[int, int, int | slice]:
    """The indices [lo, hi) of an axis of length n that `sel` touches, and the index that takes what `sel` asks
    for out of them."""
    if not isinstance(sel, slice):
        i = range(n)[sel]       # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[sel]
    if not r:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Boxes:
    """The boxes of each picture's JSON painted on the picture's plane, 0 where no box is."""
    access = "plane"            # one JSON per z plane; a region costs no more than the picture's header
    voxel_size_nm = None        # the JSONs give none
    axes = "zyx"
    dtype = np.dtype(np.uint16)

    def __init__(self, z: ZipFile, url: str, pictures: list[str], parsed: list[Annotation], canvas: tuple[int, int],
                 mode: str, only: int | None):
        self._z, self._url, self._pictures, self._canvas, self._mode = z, url, pictures, canvas, mode
        self._stated = [size for size, _ in parsed]
        # largest first (by the area the corners give), so the smaller of two overlapping boxes is on top; file
        # order breaks ties, the later box on top
        self._boxes = [sorted((b for b in boxes if only is None or b[4] == only), key=lambda b: -b[6])
                       for _, boxes in parsed]
        self._has_boxes = [bool(boxes) for _, boxes in parsed]
        self._sized: set[int] = set()       # planes whose picture's header was compared with its JSON
        self.shape = (len(pictures), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = _span(region.get("y", slice(None)), self.shape[1]), _span(region.get("x", slice(None)), self.shape[2])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._paint(range(self.shape[0])[z], ys, xs)     # IndexError when out of range, like numpy
        planes = [self._paint(k, ys, xs) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty((ys[1] - ys[0], xs[1] - xs[0]), self.dtype)[ys[2], xs[2]].shape), self.dtype)
        return np.stack(planes)

    def _paint(self, k: int, ys: tuple[int, int, int | slice], xs: tuple[int, int, int | slice]) -> np.ndarray:
        """Rows [ys[0], ys[1]) and columns [xs[0], xs[1]) of plane k, indexed by ys[2] and xs[2]. instance: a
        box's number in its JSON (from 1, counted over the boxes of every class); semantic: its class_id."""
        self._check_size(k)
        (ylo, yhi, yidx), (xlo, xhi, xidx) = ys, xs
        (h, w), (H, W) = self._stated[k], self._canvas
        dy, dx = (H - h) // 2, (W - w) // 2     # where the picture sits on its plane: its centre
        out = np.zeros((yhi - ylo, xhi - xlo), self.dtype)
        for y0, y1, x0, x1, cid, n, _ in self._boxes[k]:
            ya, yb = max(y0 + dy, ylo) - ylo, min(y1 + dy, yhi) - ylo
            xa, xb = max(x0 + dx, xlo) - xlo, min(x1 + dx, xhi) - xlo
            if ya < yb and xa < xb:
                out[ya:yb, xa:xb] = n if self._mode == "instance" else cid
        return out[yidx, xidx]

    def _check_size(self, k: int) -> None:
        """Raises unless the picture of plane k is as high and wide as its JSON states. A plane whose JSON holds
        no box (of any class) is background whatever its picture's size, and is not checked."""
        if k in self._sized or not self._has_boxes[k]:
            return
        name = f"{self._url}::{self._pictures[k]}"
        found, stated = _picture_size(self._z, self._pictures[k], name), self._stated[k]
        if found != stated:
            raise ValueError(f"{name}: the picture is {found[0]}x{found[1]} (height x width), but its JSON states "
                             f"{stated[0]}x{stated[1]}. The JSON's boxes are in the pixels of a {stated[0]}x"
                             f"{stated[1]} frame (a resized copy or a window of the picture) and the JSON does not "
                             "say where that frame lies on the picture, so they cannot be placed on this plane. "
                             "Leave such pictures out of params.glob of this array and of the raw array it pairs "
                             "with (bind them as a raw without this label)")
        self._sized.add(k)


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    canvas, mode, only = params.get("canvas"), params.get("ids"), params.get("class")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the pictures and their JSONs (got "
                         f"{list(src.urls)}); the member patterns go in params.glob and params.annotations")
    if canvas is not None and not _pair(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    url = src.urls[0]
    z = _open_zip(url, io)
    infos = {i.filename: i for i in z.infolist() if not i.is_dir()}
    names = list(infos)
    pictures = _matches(names, params.get("glob"), "glob",
                        "the pictures, the same pattern as the raw array's, e.g. 'folder/images/*'", url)
    by_stem: dict[str, str] = {}
    for name in _matches(names, params.get("annotations"), "annotations",
                         "the JSONs, one per picture and named like it, e.g. 'folder/annotations/*.json'", url):
        if by_stem.setdefault(_stem(name), name) != name:
            raise ValueError(f"params.annotations {params.get('annotations')!r} matches two files named "
                             f"{_stem(name)!r} ({by_stem[_stem(name)]}, {name}); a picture's JSON is the one of "
                             f"its file name, so the pattern holds one folder. {url} holds: {_offers(names)}")
    twice = [s for s, n in Counter(_stem(p) for p in pictures).items() if n > 1]
    lone = [p for p in pictures if _stem(p) not in by_stem]
    if twice or lone:
        raise ValueError(f"{url}: params.glob matches {len(pictures)} files, of which {len(lone)} have no JSON of "
                         f"their name among those params.annotations matches ({_cut(lone) or 'none'}) and "
                         f"{len(twice)} names are those of two files ({_cut(twice) or 'none'}). A plane is a "
                         f"picture and the JSON of its file name. The zip holds: {_offers(names)}")
    # the JSONs of the matched pictures, read in the order they lie in the zip
    parsed: dict[str, Annotation] = {}
    named: dict[int, str] = {}
    for p in sorted(pictures, key=lambda p: infos[by_stem[_stem(p)]].header_offset):
        member = by_stem[_stem(p)]
        parsed[p], classes = _annotation(z.read(infos[member]), f"{url}::{member}", p)
        for cid, cname in classes.items():
            if named.setdefault(cid, cname) != cname:
                raise ValueError(f"{url}::{member}: class_id {cid} is named {cname!r} here and {named[cid]!r} in "
                                 "another JSON of the array; the class ids must mean one thing")
    several = [n for n, c in Counter(named.values()).items() if c > 1]
    if several:
        raise ValueError(f"{url}: the JSONs give the class name(s) {several} to more than one class_id "
                         f"({sorted(named.items())}); params.class chooses by name, so a name must be one id")
    annotations = [parsed[p] for p in pictures]
    if max(len(boxes) for _, boxes in annotations) > 65535:
        raise ValueError(f"{url}: a JSON with more than 65535 instances exceeds this snippet's uint16 ids")

    boxes_of = Counter(b[4] for _, boxes in annotations for b in boxes)
    files_of = Counter(cid for _, boxes in annotations for cid in {b[4] for b in boxes})
    offer = ("the JSONs of the " + str(len(pictures)) + " pictures hold these classes (class_id 'class_name'): "
             + (_cut([f"{cid} {named[cid]!r} ({boxes_of[cid]} boxes in {files_of[cid]} pictures)"
                      for cid in sorted(named)]) or "none (no JSON holds a box)"))
    if mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}: 'instance' fills each box with its "
                         "number in its JSON (from 1; the numbers restart in every plane), 'semantic' with its "
                         f"class_id; {offer}")
    if only is not None and only not in named.values():
        raise ValueError(f"params.class {only!r} is the class_name of no box: {offer}. Give one class_name, or "
                         "leave params.class out for the boxes of every class")
    only_id = None if only is None else next(cid for cid, cname in named.items() if cname == only)

    sizes = Counter(size for size, _ in annotations)
    high, wide = max(s[0] for s in sizes), max(s[1] for s in sizes)
    stated = (f"the JSONs state these picture sizes (height x width, with the number of pictures): "
              f"{_cut([f'{ny}x{nx} ({n})' for (ny, nx), n in sizes.most_common()])}")
    if canvas is None and len(sizes) > 1:
        raise ValueError(f"params.canvas is required, as the pictures differ in size: {stated}, so the canvas that "
                         f"holds them all is [{high}, {wide}]. Give the [height, width] of the planes of the raw "
                         "array this label pairs with (the same glob, the same canvas): each picture's boxes are "
                         "placed where that array has the picture, in the centre of its plane")
    plane = (canvas[0], canvas[1]) if canvas is not None else (high, wide)
    if high > plane[0] or wide > plane[1]:
        first = next(p for p in pictures if parsed[p][0][0] > plane[0] or parsed[p][0][1] > plane[1])
        raise ValueError(f"params.canvas {list(plane)} does not hold {url}::{first}, which its JSON states to be "
                         f"{parsed[first][0][0]}x{parsed[first][0][1]} (height x width); {stated}, so the canvas "
                         f"that holds them all is [{high}, {wide}]")

    if only is None:
        # boxes of different classes on the same pixels: one plane can show one of them
        hidden, where = 0, []
        for p in pictures:
            at: dict[tuple[int, int, int, int], set[int]] = {}
            for b in parsed[p][1]:
                at.setdefault(b[:4], set()).add(b[4])
            clash = {k: v for k, v in at.items() if len(v) > 1}
            if clash:
                (y0, y1, x0, x1), ids = next(iter(clash.items()))
                hidden += sum(len(v) - 1 for v in clash.values())
                where.append(f"{p.rpartition('/')[2]} (rows {y0}..{y1 - 1}, columns {x0}..{x1 - 1}: "
                             f"{' and '.join(named[c] for c in sorted(ids))})")
        if hidden:
            raise ValueError(f"params.class is required here: in {len(where)} of the {len(pictures)} pictures a box "
                             f"covers exactly the pixels of a box of another class ({hidden} boxes would be "
                             f"hidden; e.g. {_cut(where[:3])}), and a plane holds one id per pixel. Bind one label "
                             f"per class, each with params.class; {offer}")
    return _Boxes(z, url, pictures, annotations, plane, mode, only_id)
