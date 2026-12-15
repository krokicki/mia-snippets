"""JPEG images in one folder of a zip and a Pascal VOC XML per image in another, paired by file name: one image
per z plane, and the XML's `<object>` boxes rasterised on the same plane. The box corners may be fractions of a
pixel, and a file without a partner in the other folder can be left out.

The one url names the zip. `params.images` and `params.annotations` are member patterns; a plane is a file name
(without folder and extension) that both match, in sorted order. A name only one of them matches raises and is
named, unless `params.unpaired` is `drop`. Without `params.boxes` the array is the images (a colour JPEG's
samples as c); with it the array is the boxes, filled with an object number (`instance`) or a class id
(`semantic`). A fractional corner is moved outwards to a whole pixel (min down, max up), so a box covers every
pixel it touches.

The grid of a plane is its XML's `<size>`. Where the XMLs of one array state different sizes, every plane is a
canvas of the largest height and the largest width, with each file unchanged at its top left and 0 beyond it.
`open_array` reads the zip's directory, every paired XML and, for images, the first JPEG's header; `read`
decodes the images it is asked for.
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
UNPAIRED = ("drop",)
GLOB_CHARS = "*?["
SHOWN = 40          # folders, names or classes listed in an error before it is cut
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# class name; xmin, ymin, xmax, ymax as whole pixels cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, float]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    deflated inner zip, a server without Range)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
    return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/JPEGImages/2_36.jpg` and `a/Annotations/2_36.xml`
    give 2_36."""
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
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None
    if not math.isfinite(value):
        raise ValueError(f"{name}: <{tag}> {text!r} is not a pixel coordinate")
    return value


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    value = _number(node, tag, name)
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {value!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order; no boxes for
    a file without <object>. A fractional corner is moved outwards to a whole pixel, xmin and ymin down, xmax and
    ymax up, so the box covers every pixel it touches. A box is then cut to the image: its part beyond an edge is
    no pixel of the file. One that keeps no pixel raises."""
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
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_number(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(math.floor(x0), 0), max(math.floor(y0), 0), min(math.ceil(x1), nx), min(math.ceil(y1), ny))
        if not (x0 < x1 and y0 < y1 and cut[0] < cut[2] and cut[1] < cut[3]):
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {x0!r}..{x1!r}, y {y0!r}..{y1!r}) is "
                             f"empty or lies outside the {nx}x{ny} (width x height) image")
        boxes.append((label, *cut, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int, int | None]:
    """(height, width, samples, Exif orientation or None) from the segments before the scan of an 8-bit JPEG;
    nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos, orientation = 2, None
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
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF:
            if pos + 10 > len(data):
                break
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


class _Stack:
    """One file per z plane, each plane a canvas of zeros with the file at its top left."""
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
        last = self._last
        if last is None or last[0] != k:
            last = self._last = (k, self._build(k))
        return last[1]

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

    def __init__(self, zf: ZipFile, url: str, members: list[str], sizes: list[tuple[int, int]],
                 boxed: list[bool], canvas: tuple[int, int]):
        super().__init__()
        self._zip, self._url, self._members, self._sizes, self._boxed = zf, url, members, sizes, boxed
        samples = self._check(0, _jpeg_header(zf.read(members[0]), self._name(0)))
        self._samples = samples
        self.axes = "zcyx" if samples == 3 else "zyx"
        self.shape = (len(members), *((3,) if samples == 3 else ()), *canvas)
        self.dtype = np.dtype("uint8")

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _check(self, k: int, found: tuple[int, int, int, int | None]) -> int:
        """The sample count of file k, whose height and width must be what its XML's <size> says and, where its
        XML has boxes, whose stored pixels must be the picture as it is shown (no Exif turn)."""
        ny, nx, samples, orientation = found
        if samples not in (1, 3):
            raise ValueError(f"{self._name(k)}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != self._sizes[k]:
            raise ValueError(f"{self._name(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._sizes[k][0]}x{self._sizes[k][1]}; the canvas and the boxes are placed "
                             "by <size>, so the two must agree")
        if self._boxed[k] and orientation not in (None, 1):
            raise ValueError(f"{self._name(k)}: Exif orientation {orientation}, so the stored pixels are turned "
                             "against the picture as a viewer shows it; this snippet cannot tell which of the two "
                             "the box coordinates of its XML mean")
        return samples

    def _build(self, k: int) -> np.ndarray:
        data = self._zip.read(self._members[k])     # zipfile inflates the member and checks its CRC
        header = _jpeg_header(data, self._name(k))
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.ndim not in (2, 3):
            raise ValueError(f"{self._name(k)}: decoded as {img.dtype} {img.shape}; this snippet reads 8-bit grey "
                             "(Y, X) and colour (Y, X, 3) JPEGs only")
        samples = self._check(k, (img.shape[0], img.shape[1], 1 if img.ndim == 2 else img.shape[2], header[3]))
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{self._name(k)}: a {kinds[samples]} JPEG, but the array's first file is "
                             f"{kinds[self._samples]}; all files of one array must agree")
        ny, nx = img.shape[:2]
        plane = np.zeros(self.shape[1:], self.dtype)
        if samples == 1:
            plane[:ny, :nx] = img
        else:
            plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        return plane


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], canvas: tuple[int, int], mode: str, classes: list[str]):
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the corners are moved to whole pixels and cut to the image), so the smaller of two overlapping boxes is on
        top; file order breaks ties, the later box on top. instance: 1-based object number in the file; semantic:
        1-based index of the object's name in `classes`."""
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
    mode, classes, unpaired = params.get("boxes"), params.get("classes"), params.get("unpaired")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their XMLs (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.annotations")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    if unpaired is not None and unpaired not in UNPAIRED:
        raise ValueError(f"params.unpaired must be 'drop' (a file whose name the other pattern does not match is "
                         f"left out) or absent (such a file raises), got {unpaired!r}")
    url = src.urls[0]
    zf = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _pick(names, params.get("images"), "images", "the JPEGs, e.g. 'folder/JPEGImages/*.jpg'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. 'folder/Annotations/*.xml'", url)
    stems = sorted(set(images) & set(xmls))
    lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
    if (lone_images or lone_xmls) and (unpaired is None or not stems):
        raise ValueError(f"{url}: params.images and params.annotations do not match the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}); "
                         f"{len(stems)} names have both. A plane is an image and the XML of its name. Set "
                         "params.unpaired to 'drop' (on the images and on their boxes alike) to leave the files "
                         "without a partner out, or change the patterns. The zip holds: " + _offers(names))
    # every paired XML, in the order the zip stores them (a run of small members is a few blocks read once)
    parsed: dict[str, tuple[tuple[int, int], list[Box]]] = {}
    for stem in sorted(stems, key=lambda s: zf.getinfo(xmls[s]).header_offset):
        parsed[stem] = _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}")
    sizes = [parsed[stem][0] for stem in stems]
    canvas = (max(ny for ny, _ in sizes), max(nx for _, nx in sizes))
    boxes = [parsed[stem][1] for stem in stems]
    if mode is None:
        return _Images(zf, url, [images[stem] for stem in stems], sizes, [bool(b) for b in boxes], canvas)
    used = Counter(label for file in boxes for label, *_ in file)
    offer = _cut([f"{label!r} ({n})" for label, n in used.items()]) or "no object at all"
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. The XMLs matched by "
                         f"{params.get('annotations')!r} use, with their object counts: {offer}")
    unknown = [label for label in used if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. The XMLs matched by "
                         f"{params.get('annotations')!r} use, with their object counts: {offer}")
    most = max(range(len(stems)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > 65535:
        raise ValueError(f"{url}::{xmls[stems[most]]}: {len(boxes[most])} objects exceed uint16 ids")
    return _Boxes(boxes, canvas, mode, classes)
