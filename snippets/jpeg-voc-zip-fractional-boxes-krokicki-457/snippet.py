"""JPEG images of one shape in one folder of a zip, and the Pascal VOC XML of each image's name in another: one
image per z plane, and its `<object>` boxes, whose corners may be fractional, rasterised on the same plane.

The one url names the zip. `params.images` and `params.annotations` are member patterns; a plane is an image and
the XML of its file name (without folder and extension), and the sorted names are the z planes. A name that has
only one of the two files raises at open unless `params.skip` lists it, so the image array and the box array of
one binding hold the same file in the same plane. Without `params.boxes` the array is the images (a colour
JPEG's samples as c); with it the array is the boxes, filled with an object number (`instance`) or a class id
(`semantic`). A box fills every pixel it touches: `xmin`/`ymin` are floored and `xmax`/`ymax` ceiled.

`open_array` reads the zip's directory, every XML of the array and, for images, the first JPEG's header; `read`
decodes the images it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from math import ceil, floor, isfinite
from xml.etree import ElementTree
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 40              # folders, names, sizes or classes listed in an error before it is cut
XML_MAX = 1 << 24       # bytes of the longest XML that is inflated and parsed
HEAD = 1 << 16          # bytes of a JPEG inflated at a time while looking for its frame header
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# class name; then the pixels painted, rows [y0, y1) and columns [x0, x1)
Box = tuple[str, int, int, int, int]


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
    """A member's file name without its folder and extension: `a/JPEGImages/0_11.jpg` and `a/Annotations/0_11.xml`
    both give 0_11."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _quoted(stems: list[str]) -> str:
    """Stems as a YAML list a binding can take as it is. Each is quoted: unquoted, YAML reads 0_107 as a number."""
    return "[" + _cut([f'"{s}"' for s in stems]) + "]"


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
    if not isfinite(value):
        raise ValueError(f"{name}: <{tag}> {text!r} is not a finite number")
    return value


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    value = _number(node, tag, name)
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {node.findtext(tag)!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order.

    A corner is a position in 0-based image coordinates, pixel (y, x) being the unit square from (x, y) to
    (x + 1, y + 1), and a box is every pixel it touches: xmin and ymin are floored, xmax and ymax ceiled (whole
    corners stay as they are, columns [xmin, xmax) and rows [ymin, ymax)). The part of a box beyond an edge of the
    image is no pixel of the file and is cut. A box without area, or with no pixel left after the cut, raises."""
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
        xmin, ymin, xmax, ymax = (_number(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        said = f"{name}: box {len(boxes) + 1} ({label!r}, x {xmin:g}..{xmax:g}, y {ymin:g}..{ymax:g})"
        if xmax <= xmin or ymax <= ymin:
            raise ValueError(f"{said} has no area")
        x0, y0 = max(floor(xmin), 0), max(floor(ymin), 0)
        x1, y1 = min(ceil(xmax), nx), min(ceil(ymax), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{said} lies outside the {nx}x{ny} (width x height) image")
        boxes.append((label, x0, y0, x1, y1))
    return (ny, nx), boxes


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, samples) from the start-of-frame segment of an 8-bit JPEG, or None when `data`, the start
    of the file, ends before that segment. Nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos}")
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker in SOF:
            if pos + 10 > len(data):
                return None
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9])
        if marker in (0xDA, 0xD9):                      # start of scan, end of image: no frame header before it
            raise ValueError(f"{name}: no JPEG start-of-frame segment found")
        pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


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
        self._samples = self._check(0, self._first_header())
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(members), *((3,) if self._samples == 3 else ()), *size)
        self.dtype = np.dtype("uint8")

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _first_header(self) -> tuple[int, int, int]:
        """(height, width, samples) of the first JPEG, inflating no more of it than up to its frame header."""
        data = b""
        with self._zip.open(self._members[0]) as fh:
            while more := fh.read(HEAD):
                data += more
                found = _jpeg_header(data, self._name(0))
                if found is not None:
                    return found
        raise ValueError(f"{self._name(0)}: no JPEG start-of-frame segment found")

    def _check(self, k: int, found: tuple[int, int, int]) -> int:
        """The sample count of file k, whose (height, width) must be what the XMLs' <size> says."""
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
        if data[:3] != b"\xff\xd8\xff":
            raise ValueError(f"{self._name(k)} is not a JPEG (starts {data[:4]!r})")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.ndim not in (2, 3):
            raise ValueError(f"{self._name(k)}: decoded as {img.dtype} {img.shape}; this snippet reads 8-bit grey "
                             "(Y, X) and colour (Y, X, 3) JPEGs only")
        samples = self._check(k, (img.shape[0], img.shape[1], 1 if img.ndim == 2 else img.shape[2]))
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{self._name(k)}: a {kinds[samples]} JPEG, but the array's first file is "
                             f"{kinds[self._samples]}; all files of one array must agree")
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
        """Boxes filled over rows [y0, y1) and columns [x0, x1), largest first (by the pixels painted), so the
        smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. instance:
        1-based object number in the file; semantic: 1-based index of the object's name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        boxes = self._boxes[k]
        for i in sorted(range(len(boxes)), key=lambda i: -(boxes[i][3] - boxes[i][1]) * (boxes[i][4] - boxes[i][2])):
            label, x0, y0, x1, y1 = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
        return plane


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def _pairs(images: dict[str, str], xmls: dict[str, str], skip: object, url: str, names: list[str]) -> list[str]:
    """The file names that are planes, sorted: those with an image and an XML, without the ones `skip` lists.
    A name with one of the two files only must be in `skip`, and a name in `skip` must be a file's."""
    if skip is None:
        skip = []
    if not (isinstance(skip, list) and all(isinstance(s, str) and s for s in skip) and len(set(skip)) == len(skip)):
        raise ValueError(f"params.skip must be a list of distinct file names without folder and extension, each a "
                         f"quoted string (unquoted, YAML reads 0_107 as a number), e.g. [\"0_107\"]; got {skip!r}")
    lone_images = sorted(set(images) - set(xmls) - set(skip))
    lone_xmls = sorted(set(xmls) - set(images) - set(skip))
    if lone_images or lone_xmls:
        raise ValueError(f"{url}: params.images and params.annotations do not hold the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}). "
                         "A plane is an image and the XML of its name. To leave these files out, give every "
                         f"array of the pair params.skip {_quoted(sorted([*skip, *lone_images, *lone_xmls]))}; "
                         f"otherwise change the patterns. The zip holds: {_offers(names)}")
    absent = [s for s in skip if s not in images and s not in xmls]
    if absent:
        raise ValueError(f"params.skip names {_quoted(absent)}, which neither params.images nor "
                         f"params.annotations matches; the patterns match {len(images)} images and {len(xmls)} "
                         f"XMLs, e.g. {_cut(sorted(set(images) | set(xmls))[:5])}. A name in skip that is no file "
                         "raises, so a changed zip is noticed instead of shifting z")
    stems = sorted(set(images) - set(skip))
    if not stems:
        raise ValueError(f"params.skip leaves no file: it lists all {len(images)} names the patterns match")
    return stems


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
    images = _pick(names, params.get("images"), "images", "the JPEGs, e.g. 'folder/JPEGImages/*.jpg'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. 'folder/Annotations/*.xml'", url)
    stems = _pairs(images, xmls, params.get("skip"), url, names)
    # every XML, in the order the zip stores them (a run of small members is a few blocks read once)
    parsed: dict[str, tuple[tuple[int, int], list[Box]]] = {}
    for stem in sorted(stems, key=lambda s: zf.getinfo(xmls[s]).header_offset):
        if zf.getinfo(xmls[stem]).file_size > XML_MAX:
            raise ValueError(f"{url}::{xmls[stem]}: {zf.getinfo(xmls[stem]).file_size} bytes, more than the "
                             f"{XML_MAX} this snippet reads of one XML")
        parsed[stem] = _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}")
    by_size: dict[tuple[int, int], list[str]] = {}
    for stem in stems:
        by_size.setdefault(parsed[stem][0], []).append(stem)
    if len(by_size) > 1:
        found = "; ".join(f"{ny}x{nx}: {len(of)} ({_quoted(of[:3])[1:-1]}{', ...' if len(of) > 3 else ''})"
                          for (ny, nx), of in sorted(by_size.items(), key=lambda item: -len(item[1]))[:SHOWN])
        raise ValueError(f"{url}: the XMLs matched by {params.get('annotations')!r} state {len(by_size)} image "
                         f"sizes in <size> (height x width: files, the first names): {found}. An array has one "
                         "shape and this snippet adds no pixels: give one array per size, by patterns that match "
                         "one size or by params.skip for the others")
    (size,) = by_size
    if mode is None:
        return _Images(zf, url, [images[stem] for stem in stems], size)
    boxes = [parsed[stem][1] for stem in stems]
    used = Counter(label for file in boxes for label, *_ in file)
    offer = _cut([f"{label!r} ({n})" for label, n in used.items()]) or "no <object> at all"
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
    return _Boxes(boxes, size, mode, classes)
