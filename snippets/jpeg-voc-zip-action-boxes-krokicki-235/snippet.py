"""JPEG images of one height and width and the Pascal VOC XMLs of their names, in two folders of one zip: one
image per z plane, or its `<object>` boxes rasterised on the same plane.

The XMLs are of the kind a VOC template leaves behind: `<name>` holds the template's value in every object and
the class is in `<action>`; the `<bndbox>` corners are fractional pixels and a box may reach past the image.
The class of an object is its `<action>`, or its `<name>` where it has none. A pixel belongs to a box when its
centre lies in it, and the part of a box beyond `<size>` is cut off.

The one url names the zip. `params.images` and `params.annotations` are member patterns that must match the same
file names (without folder and extension); the sorted names are the z planes. Without `params.boxes` the array
is the images (a colour JPEG's samples as c); with it the array is the boxes, filled with an object number
(`instance`) or a class id (`semantic`). `open_array` reads the zip's directory, every matched XML and, for
images, the first JPEG's header; `read` decodes the images it is asked for.
"""
import math
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from xml.etree import ElementTree
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 40          # folders, names, sizes or classes listed in an error before it is cut
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# class; xmin, ymin, xmax, ymax as whole pixels, cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, float]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    deflated inner zip, a server without Range)."""
    try:
        fh = io.open(url)
        # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members.
        # Reading the directory is the first range request, so a server that ignores Range is found here
        return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `images/p-0001.jpg` and `annotation/p-0001.xml`
    both give p-0001."""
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


def _pick(names: list[str], pattern: object, param: str, what: str, url: str) -> dict[str, str]:
    """The members `pattern` matches, by stem. A missing pattern, one that matches nothing and one that matches
    two files of one stem raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names)}")
    by_stem: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _stem(name) in by_stem:
            raise ValueError(f"params.{param} {pattern!r} matches two files named {_stem(name)!r} "
                             f"({by_stem[_stem(name)]}, {name}); the planes are told apart by file name, so one "
                             f"array holds one folder. {url} holds: {_offers(names)}")
        by_stem[_stem(name)] = name
    if not by_stem:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    return by_stem


def _number(node: ElementTree.Element | None, tag: str, name: str) -> float:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}")
    return value


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    value = _number(node, tag, name)
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {value!r} is not a whole number of pixels")
    return int(value)


def _pixels(low: float, high: float, extent: int) -> tuple[int, int]:
    """The pixels [first, end) of one axis whose centres lie in [low, high), pixel k being [k, k + 1), cut to
    the image's 0..extent. Whole-number corners give [low, high) itself."""
    return max(math.ceil(low - 0.5), 0), min(math.ceil(high - 0.5), extent)


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order: [] for a
    file without <object>. A box that keeps no pixel raises."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{name}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", name), _whole(size, "width", name)
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{name}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Box] = []
    for obj in root.findall("object"):
        label = (obj.findtext("action") or "").strip() or (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has neither an <action> nor a <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_number(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        (px0, px1), (py0, py1) = _pixels(x0, x1, nx), _pixels(y0, y1, ny)
        if px0 >= px1 or py0 >= py1:
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) holds no pixel "
                             f"centre of the {nx}x{ny} (width x height) image: it is empty, narrower than a pixel "
                             "or outside the image")
        boxes.append((label, px0, py0, px1, py1, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, samples) from the start-of-frame segment of an 8-bit JPEG; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            break
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF:
            if pos + 10 > len(data):
                break
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9])
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


class _Stack:
    """One file per z plane."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # a JPEG's density is a print size, and VOC XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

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


class _Images(_Stack):
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, zf: ZipFile, url: str, members: list[str], size: tuple[int, int]):
        super().__init__()
        self._zip, self._url, self._members, self._size = zf, url, members, size
        self._samples = self._check(0, _jpeg_header(zf.read(members[0]), self._name(0)))
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(members), *((3,) if self._samples == 3 else ()), *size)
        self.dtype = np.dtype("uint8")

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _check(self, k: int, found: tuple[int, int, int]) -> int:
        """The sample count of file k, whose height and width must be what the XMLs' <size> says."""
        ny, nx, samples = found
        if samples not in (1, 3):
            raise ValueError(f"{self._name(k)}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != self._size:
            raise ValueError(f"{self._name(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._size[0]}x{self._size[1]}; the boxes are placed by <size>, so the two "
                             "must agree")
        return samples

    def _build(self, k: int) -> np.ndarray:
        data = self._zip.read(self._members[k])     # zipfile inflates the member and checks its CRC
        samples = self._check(k, _jpeg_header(data, self._name(k)))     # refused before it is decoded
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{self._name(k)}: a {kinds[samples]} JPEG, but the array's first file is "
                             f"{kinds[self._samples]}; all files of one array must agree")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        want = self._size if samples == 1 else (*self._size, 3)
        if img.dtype != self.dtype or img.shape != want:
            raise ValueError(f"{self._name(k)}: decoded as {img.dtype} {img.shape}, its header says uint8 {want}")
        return img if samples == 1 else np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], size: tuple[int, int], mode: str, classes: list[str]):
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over their pixels, largest first (by the area the XML gives, before rounding and the cut
        to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the later box
        on top. instance: 1-based object number in the file; semantic: 1-based index of the object's class in
        `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
            label, x0, y0, x1, y1, _ = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
        return plane


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes = params.get("boxes"), params.get("classes")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their XMLs (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.annotations")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _pick(names, params.get("images"), "images", "the JPEGs, e.g. 'folder/*.jpg'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. 'folder/*.xml'", url)
    lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
    if lone_images or lone_xmls:
        raise ValueError(f"{url}: params.images and params.annotations do not hold the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}). "
                         "A plane is an image and the XML of its name, so both patterns must match the same "
                         f"names. The zip holds: {_offers(names)}")
    stems = sorted(images)
    # every XML, in the order the zip stores them (a run of small members is a few blocks read once)
    parsed: dict[str, tuple[tuple[int, int], list[Box]]] = {}
    for stem in sorted(stems, key=lambda s: zf.getinfo(xmls[s]).header_offset):
        parsed[stem] = _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}")
    sizes = Counter(parsed[stem][0] for stem in stems)
    if len(sizes) > 1:
        first = {size: next(xmls[s] for s in stems if parsed[s][0] == size) for size in sizes}
        offer = _cut([f"{ny}x{nx} ({n} files, e.g. {first[ny, nx]})" for (ny, nx), n in sizes.most_common()])
        raise ValueError(f"{url}: the XMLs matched by {params.get('annotations')!r} give {len(sizes)} image sizes "
                         f"in <size> (height x width): {offer}. An array has one shape, so one array holds the "
                         "files of one size: bind each size with patterns that match only its files, or read "
                         "images of differing size with a snippet that puts them on a canvas")
    size = next(iter(sizes))
    if mode is None:
        return _Images(zf, url, [images[stem] for stem in stems], size)
    boxes = [parsed[stem][1] for stem in stems]
    used = Counter(label for file in boxes for label, *_ in file)
    offer = _cut([f"{label!r} ({n})" for label, n in used.most_common()]) or "no object at all"
    told = (f"The XMLs matched by {params.get('annotations')!r} use, with their object counts (an object's class "
            f"is its <action>, or its <name> where it has none): {offer}")
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError("params.classes is required with params.boxes: every class the XMLs use, as a list of "
                         f"distinct strings in class id order, got {classes!r}. {told}")
    unknown = [label for label in used if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. {told}")
    most = max(range(len(stems)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > 65535:
        raise ValueError(f"{url}::{xmls[stems[most]]}: {len(boxes[most])} objects exceed uint16 ids")
    return _Boxes(boxes, size, mode, classes)
