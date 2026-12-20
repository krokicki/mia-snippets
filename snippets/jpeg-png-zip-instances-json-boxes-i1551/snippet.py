"""JPEG and PNG pictures of one zip, each with a JSON that names it and states its size and its boxes
(`{"image": "<file name>", "width", "height", "instances": [{"class_id", "class_name", "bbox": [x0, y0, x1, y1]}]}`):
one picture per z plane with red, green and blue as the c axis (`zcyx`, uint8), or, with `params.ids`, the boxes
of its JSON painted on the same plane (`zyx`, uint16).

The one url names the zip. `params.annotations` is a member pattern for the JSONs and `params.glob` one for the
pictures; a JSON is paired with the picture whose file name is its `image`. An array has one shape and this
snippet adds no pixels, so an array holds the pictures of ONE size: `params.size` chooses it among the sizes the
JSONs state, and the pictures of that size, sorted by member name as strings, are the z planes. Arrays that are
given the same `glob`, `annotations` and `size` hold the same file in the same plane.

`open_array` reads the zip's directory, every matched JSON (they are small and lie together in the zip) and the
header of the array's first picture. It reads no other picture: `read` fetches and decodes the picture of the
plane it is asked for. A picture whose height and width are not what its JSON states raises (the first at open,
the others at read): the boxes of such a JSON have no place on the picture.
"""
import io as stdio
import json
import math
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ID_MODES = ("semantic", "instance")
GLOB_CHARS = "*?["
SHOWN = 12                  # folders, names, sizes or classes listed in an error before it is cut
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
HEAD = 1 << 16              # bytes of a JPEG read first when only its header is wanted
BUFFER = 1 << 20            # the zip is read through a buffer of one of io's blocks: the JSONs are a few reads
FORM = ("this snippet reads a JSON object with `image` (the picture's file name), `width` and `height` (of the "
        "picture) and `instances` (a list of {class_id, class_name, bbox: [x0, y0, x1, y1]})")

Size = tuple[int, int]      # (height, width)
# class_id, class_name; the columns [x0, x1) and rows [y0, y1) the box covers, cut to the picture; its area as
# the corners give it
Box = tuple[int, str, int, int, int, int, float]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`: read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    deflated inner zip, a server without Range)."""
    try:
        return ZipFile(stdio.BufferedReader(io.open(url), BUFFER))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _cut(items: list[str], sep: str = ", ") -> str:
    return sep.join(items[:SHOWN]) + (f"{sep}... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _pick(names: list[str], pattern: object, param: str, what: str, url: str) -> list[str]:
    """The members `pattern` matches, sorted by name. A missing pattern and one that matches nothing raise,
    naming what the zip holds."""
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


def _annotation(data: bytes, name: str) -> tuple[Size, str, list[Box]]:
    """One JSON: its picture's (height, width), the file name it gives for the picture, its boxes in file order.

    `bbox` is [x0, y0, x1, y1], the corners of a rectangle in picture coordinates where pixel (row y, column x)
    is the square [x, x + 1) x [y, y + 1). The box covers the pixels whose centre lies in [x0, x1) x [y0, y1):
    for corners that are whole numbers, columns x0 .. x1 - 1 and rows y0 .. y1 - 1. A box is cut to the
    picture; one that keeps no pixel raises."""
    try:
        doc = json.loads(data)
    except ValueError as e:     # JSONDecodeError and UnicodeDecodeError
        raise ValueError(f"{name}: not a JSON file ({e})") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: a JSON {type(doc).__name__}; {FORM}")
    image, instances = doc.get("image"), doc.get("instances")
    if (not isinstance(image, str) or not _base(image) or not _whole(doc.get("height"))
            or not _whole(doc.get("width")) or not isinstance(instances, list)):
        raise ValueError(f"{name}: {FORM}; this file has the keys {_cut(sorted(map(str, doc)))}")
    ny, nx = int(doc["height"]), int(doc["width"])
    boxes: list[Box] = []
    for n, obj in enumerate(instances, 1):
        obj = obj if isinstance(obj, dict) else {}
        cid, cname, bbox = obj.get("class_id"), obj.get("class_name"), obj.get("bbox")
        if not _whole(cid) or cid > 65535 or not isinstance(cname, str) or not cname:
            raise ValueError(f"{name}: instance {n} has no `class_id` (a whole number from 1 to 65535) with a "
                             f"`class_name` text: {str(instances[n - 1])[:160]}")
        if not (isinstance(bbox, list) and len(bbox) == 4 and all(_number(v) for v in bbox)):
            raise ValueError(f"{name}: instance {n} ({cname!r}) has no `bbox` of four numbers [x0, y0, x1, y1]: "
                             f"{str(bbox)[:120]}")
        xmin, ymin, xmax, ymax = bbox
        x0, y0 = max(math.ceil(xmin - 0.5), 0), max(math.ceil(ymin - 0.5), 0)
        x1, y1 = min(math.ceil(xmax - 0.5), nx), min(math.ceil(ymax - 0.5), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{name}: instance {n} ({cname!r}, bbox {bbox}) is empty or lies outside the "
                             f"{ny}x{nx} (height x width) picture; bbox is read as [x0, y0, x1, y1]")
        boxes.append((int(cid), cname, x0, y0, x1, y1, (xmax - xmin) * (ymax - ymin)))
    return (ny, nx), _base(image), boxes


def _png_header(data: bytes, name: str) -> Size:
    """(height, width) of the PNG whose first bytes are `data`; raises on a PNG this snippet does not read."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in PNG_KINDS:
        what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; this snippet reads 8-bit grey, grey+alpha, RGB and "
                         "RGBA PNGs only")
    return height, width


def _jpeg_header(data: bytes) -> Size | None:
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


def _header(z: ZipFile, member: str, name: str) -> Size:
    """(height, width) of a picture from its header: the first bytes of the member are inflated, not the member."""
    with z.open(member) as f:
        data = f.read(32)           # a PNG's signature and IHDR
        if data[:8] == PNG:
            return _png_header(data, name)
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r})")
        data += f.read(HEAD)        # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_header(data)
            if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_header(data + f.read())
        except ValueError as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _decode(data: bytes, name: str) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB, told to be a JPEG or a PNG by its first bytes."""
    if data[:8] == PNG:
        _png_header(data, name)
        a = np.asarray(imagecodecs.png_decode(data))
        if a.ndim == 3 and a.shape[2] in (2, 4):    # grey+alpha, RGBA, or a transparent colour (tRNS)
            if int(a[:, :, -1].min()) != 255:
                raise ValueError(f"{name}: the PNG's alpha is not 255 everywhere (its minimum is "
                                 f"{int(a[:, :, -1].min())}), so it says something about the pixels; this snippet "
                                 "drops only an alpha sample that is fully opaque")
            a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
        what = "PNG"
    elif data[:3] == JPEG:
        a = np.asarray(imagecodecs.jpeg_decode(data))
        what = "JPEG"
    else:
        raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {data[:8]!r})")
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3) pictures only")
    if a.ndim == 2:                                 # grey: the same value in R, G and B
        a = np.repeat(a[:, :, None], 3, axis=2)
    return a


def _mismatch(name: str, found: Size, stated: Size, annotation: str) -> ValueError:
    return ValueError(f"{name}: the picture is {found[0]}x{found[1]} (height x width) but its JSON ({annotation}) "
                      f"states {stated[0]}x{stated[1]}. The planes are chosen and the boxes are placed by the "
                      "JSON's `height` and `width`, so a JSON that describes another frame than its picture (a "
                      "tile of it, a resized copy) gives boxes that have no place on the picture: this snippet "
                      "does not read such a pair. Choose a params.size whose pictures have the size their JSONs "
                      "state")


class _Stack:
    """One file per z plane, every plane of the array's one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # the JSONs give none; a JPEG's JFIF density and a PNG's pHYs are print sizes

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its patches and c planes

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[idx].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Stack):
    """The pictures: (3, Y, X) per plane, c = R, G, B."""
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, z: ZipFile, url: str, pairs: list[tuple[str, str]], size: Size):
        super().__init__()
        self._z, self._url, self._pairs, self._size = z, url, pairs, size   # pairs: (picture member, JSON member)
        self.shape = (len(pairs), 3, *size)

    def _build(self, k: int) -> np.ndarray:
        member, annotation = self._pairs[k]
        name = f"{self._url}::{member}"
        img = _decode(self._z.read(member), name)       # zipfile inflates the member and checks its CRC
        if img.shape[:2] != self._size:
            raise _mismatch(name, (img.shape[0], img.shape[1]), self._size, annotation)
        return np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Boxes(_Stack):
    """The boxes of each JSON painted on its plane: uint16, 0 where no box is."""
    axes = "zyx"
    dtype = np.dtype(np.uint16)

    def __init__(self, boxes: list[list[Box]], size: Size, mode: str, only: str | None):
        super().__init__()
        self._boxes, self._mode, self._only = boxes, mode, only
        self.shape = (len(boxes), *size)

    def _build(self, k: int) -> np.ndarray:
        """Boxes painted largest first (by the area their corners give, before the cut to the picture), so the
        smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. semantic: the
        instance's class_id; instance: its 1-based number in the file's `instances`. With a class_name only
        that class's boxes are painted, with the same values."""
        plane = np.zeros(self.shape[1:], self.dtype)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][6]):
            cid, cname, x0, y0, x1, y1, _ = boxes[i]
            if self._only is None or cname == self._only:
                plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else cid
        return plane


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _classes(files: list[list[Box]]) -> str:
    """The classes a set of JSONs uses, as `id 'name' (number of instances)` in id order."""
    count = Counter((cid, cname) for boxes in files for cid, cname, *_ in boxes)
    return _cut([f"{cid} {cname!r} ({n})" for (cid, cname), n in sorted(count.items())]) or "none (no instance)"


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    size, count, mode, only = params.get("size"), params.get("count"), params.get("ids"), params.get("class_name")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the pictures and their JSONs (got "
                         f"{list(src.urls)}); the member patterns go in params.glob and params.annotations")
    if size is not None and not _pair(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if mode is not None and mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES} (the array is then the boxes; leave it out for "
                         f"the pictures), got {mode!r}")
    if only is not None and (not isinstance(only, str) or not only):
        raise ValueError(f"params.class_name must be one `class_name` of the JSONs, got {only!r}")
    if only is not None and mode is None:
        raise ValueError(f"params.class_name {only!r} goes with params.ids (the array is then the boxes of that "
                         f"class); without ids the array is the pictures. Set ids to one of {ID_MODES}, or drop "
                         "class_name")
    url = src.urls[0]
    z = _open_zip(url, io)
    names = [n for n in z.namelist() if not n.endswith("/")]
    jsons = _pick(names, params.get("annotations"), "annotations",
                  "the JSONs, one per picture, e.g. 'folder/annotations/*.json'", url)
    pictures = _pick(names, params.get("glob"), "glob",
                     "the JPEG and PNG pictures the JSONs name, e.g. 'folder/images/*'", url)
    if set(jsons) & set(pictures):
        both = sorted(set(jsons) & set(pictures))
        raise ValueError(f"params.glob and params.annotations both match {_cut(both)}: one is the pattern of the "
                         f"pictures, the other of their JSONs. {url} holds: {_offers(names)}")
    by_base: dict[str, str] = {}
    for member in pictures:
        if _base(member) in by_base:
            raise ValueError(f"params.glob {params.get('glob')!r} matches two files named {_base(member)!r} "
                             f"({by_base[_base(member)]}, {member}); a JSON names its picture by file name, so "
                             f"one array holds one folder. {url} holds: {_offers(names)}")
        by_base[_base(member)] = member

    # picture member -> (its JSON's member, the size the JSON states, its boxes)
    paired: dict[str, tuple[str, Size, list[Box]]] = {}
    lone_jsons: list[str] = []
    for member in jsons:
        stated, image, boxes = _annotation(z.read(member), f"{url}::{member}")
        picture = by_base.get(image)
        if picture is None:
            lone_jsons.append(f"{_base(member)} (image {image!r})")
        elif picture in paired:
            raise ValueError(f"{url}: {paired[picture][0]} and {member} both give {image!r} as their `image`; a "
                             "plane is one picture and its one JSON")
        else:
            paired[picture] = (member, stated, boxes)
    lone_pictures = [_base(p) for p in pictures if p not in paired]
    if lone_jsons or lone_pictures:
        raise ValueError(f"{url}: params.glob and params.annotations do not pair up: {len(lone_jsons)} of "
                         f"{len(jsons)} JSONs name a picture that params.glob does not match "
                         f"({_cut(lone_jsons) or 'none'}) and {len(lone_pictures)} of {len(pictures)} pictures "
                         f"are named by no JSON ({_cut(lone_pictures) or 'none'}). A plane is a picture and the "
                         "JSON whose `image` is its file name, so both patterns must cover the same pictures. "
                         f"The zip holds: {_offers(names)}")
    names_by_class: dict[int, set[str]] = {}
    ids_by_class: dict[str, set[int]] = {}
    for _, _, boxes in paired.values():
        for cid, cname, *_ in boxes:
            names_by_class.setdefault(cid, set()).add(cname)
            ids_by_class.setdefault(cname, set()).add(cid)
    every = _classes([boxes for _, _, boxes in paired.values()])
    if any(len(v) > 1 for v in names_by_class.values()) or any(len(v) > 1 for v in ids_by_class.values()):
        raise ValueError(f"{url}: the JSONs do not agree on their classes: a class_id has two class_names or a "
                         f"class_name two class_ids, so an id would not mean one class. They use, as id 'name' "
                         f"(instances): {every}")

    members = sorted(paired)        # by member name as strings: the order of the planes
    sizes = Counter(paired[m][1] for m in members)
    first: dict[Size, str] = {}
    for m in members:
        first.setdefault(paired[m][1], _base(m))
    offer = ("the JSONs state these picture sizes [height, width], with the number of pictures and the first of "
             "them: " + _cut([f"[{s[0]}, {s[1]}] has {n} ({first[s]})" for s, n in sizes.most_common()], "; ")
             + ". A size is what a JSON states: the array's first picture is checked against it at open and "
             "every picture when its plane is read")
    if size is None and len(sizes) > 1:
        raise ValueError("params.size is required, as the pictures differ in size: [height, width] of the "
                         f"pictures this array holds; {offer}. One array holds the pictures of one size, so bind "
                         "one raw (and its labels) per size")
    chosen: Size = (size[0], size[1]) if size is not None else next(iter(sizes))
    if chosen not in sizes:
        raise ValueError(f"params.size {size} [height, width] is the size of no picture; {offer}")
    members = [m for m in members if paired[m][1] == chosen]
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count}, but {len(members)} of the {len(paired)} pictures that "
                         f"params.glob matches are [{chosen[0]}, {chosen[1]}]; {offer}")
    name = f"{url}::{members[0]}"
    found = _header(z, members[0], name)
    if found != chosen:
        raise _mismatch(name, found, chosen, paired[members[0]][0])

    if mode is None:
        return _Pictures(z, url, [(m, paired[m][0]) for m in members], chosen)
    boxes = [paired[m][2] for m in members]
    if only is not None and only not in ids_by_class:
        raise ValueError(f"params.class_name {only!r} is the class_name of no instance. The JSONs of the "
                         f"{len(members)} pictures of [{chosen[0]}, {chosen[1]}] use, as id 'name' (instances): "
                         f"{_classes(boxes)}; those of all {len(paired)} pictures: {every}")
    if max(len(file) for file in boxes) > 65535:
        raise ValueError(f"{url}: a JSON with more than 65535 instances exceeds uint16 ids")
    return _Boxes(boxes, chosen, mode, only)
