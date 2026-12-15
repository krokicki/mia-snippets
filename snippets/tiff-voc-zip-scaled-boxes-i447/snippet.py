"""Single-page TIFF images of one shape, members of one zip, and the Pascal VOC XMLs (labelImg) that annotate
some of them by file name: one image per z plane, or its `<object>` boxes rasterised on the image's own grid.

The one url names the zip. `params.images` and `params.annotations` are member patterns; the planes are the file
names (without folder and extension) of the XMLs that `annotations` matches, sorted, and each must have an image
among those that `images` matches. An image without an XML is no plane, so one image folder serves several
annotation folders (a train and a test split). Without `params.boxes` the array is the images (an RGB TIFF's
samples as c); with it the array is the boxes, filled with an object number (`instance`) or a class id
(`semantic`).

The boxes need not be in image pixels. An XML's `<size>` is the picture the annotator drew on, which may be the
image reduced by a whole factor, alone or beside other pictures of the same field. The factor is image height /
`<size>` height; a box covers the image pixels [factor * min, factor * max) and is cut to the image.

`open_array` reads the zip's directory and the first image (its header only is parsed) and, for boxes, every
matched XML; `read` inflates and decodes the images it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, BytesIO, RawIOBase
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 40          # folders, names or classes listed in an error before it is cut
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

RawBox = tuple[str, int, int, int, int]         # class name; xmin, ymin, xmax, ymax as the XML gives them
Box = tuple[str, int, int, int, int, int]       # class name; x0, y0, x1, y1 in image pixels, cut to the image; area


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (in the 1 MiB blocks `io` keeps), else staged whole (a
    server without Range)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return ZipFile(io.fetch(url))
    # zipfile reads a member in many small pieces; one buffer of a block serves a run of small members
    return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/b/r06c04f01p01.tiff` gives r06c04f01p01."""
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


def _whole(node: ElementTree.Element | None, tag: str, name: str) -> int:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():
        raise ValueError(f"{name}: <{tag}> {text!r} is not a whole number of pixels")
    return int(value)


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[RawBox]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order and in the
    file's own coordinates."""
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
    boxes: list[RawBox] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(boxes) + 1} has no <name>")
        bb = obj.find("bndbox")
        boxes.append((label, *(_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))))
    return (ny, nx), boxes


def _factor(image: tuple[int, int], size: tuple[int, int], name: str) -> int:
    """How many image pixels one unit of an XML's box coordinates is: image height / <size> height. The picture
    the boxes were drawn on is the image reduced by that whole factor, and <size> is that picture alone or several
    of its width side by side (the field's other renderings beside it), the image being the first."""
    (ny, nx), (sy, sx) = image, size
    factor = ny // sy
    if factor < 1 or factor * sy != ny or (factor * sx) % nx:
        raise ValueError(f"{name}: <size> {sx}x{sy} (width x height) does not fit the {nx}x{ny} image: this "
                         "snippet places boxes by image height / <size> height, which must be a whole number, "
                         "and <size> width times it must be the image's width, once or a whole number of times "
                         "(pictures side by side)")
    return factor


def _place(boxes: list[RawBox], factor: int, image: tuple[int, int], name: str) -> list[Box]:
    """The boxes in image pixels: every coordinate times `factor`, the box then cut to the image (its part beyond
    an edge is no pixel of the image). One that keeps no pixel raises."""
    ny, nx = image
    placed: list[Box] = []
    for n, (label, x0, y0, x1, y1) in enumerate(boxes, 1):
        cut = (max(factor * x0, 0), max(factor * y0, 0), min(factor * x1, nx), min(factor * y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{name}: box {n} ({label!r}, x {x0}..{x1}, y {y0}..{y1}, times {factor}) is empty "
                             f"or lies outside the {nx}x{ny} (width x height) image")
        placed.append((label, *cut, (x1 - x0) * (y1 - y0)))
    return placed


def _tiff(data: bytes, name: str, pixels: bool) -> tuple[tuple[int, ...], np.dtype, np.ndarray | None]:
    """A single-page grey (Y, X) or colour (Y, X, S) TIFF: its shape and dtype, and its pixels when asked."""
    if data[:4] not in TIFF_MAGIC:
        raise ValueError(f"{name} is not a TIFF (starts {data[:4]!r})")
    with tifffile.TiffFile(BytesIO(data)) as tif:
        s = tif.series[0]
        if len(tif.series) != 1 or s.axes not in ("YX", "YXS"):
            raise ValueError(f"{name}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series; "
                             "this snippet reads single-page YX and YXS (RGB) images only")
        if tif.pages[0].photometric == tifffile.PHOTOMETRIC.PALETTE:
            raise ValueError(f"{name}: a palette (colour-mapped) TIFF; its values are colour indices, not "
                             "intensities")
        return tuple(s.shape), np.dtype(s.dtype), np.asarray(s.asarray()) if pixels else None


class _Stack:
    """One file per z plane."""
    access = "plane"            # any y/x region of a plane costs its whole file: the members are deflated
    voxel_size_nm = None        # see README: the TIFFs' resolution tag is not a sample-plane size, VOC has none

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
    """The TIFFs: (Y, X) per plane for grey files, (S, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, zf: ZipFile, url: str, members: list[str], first: tuple[tuple[int, ...], np.dtype]):
        super().__init__()
        self._zip, self._url, self._members = zf, url, members
        self._file_shape, self.dtype = first
        ny, nx, *samples = self._file_shape
        self.axes = "zcyx" if samples else "zyx"
        self.shape = (len(members), *samples, ny, nx)

    def _build(self, k: int) -> np.ndarray:
        name = f"{self._url}::{self._members[k]}"
        shape, dtype, img = _tiff(self._zip.read(self._members[k]), name, True)     # zipfile checks the CRC
        if shape != self._file_shape or dtype != self.dtype:
            raise ValueError(f"{name}: {dtype} {shape} differs from the array's first image "
                             f"({self._url}::{self._members[0]}: {self.dtype} {self._file_shape}); all images of "
                             "one array must have one shape and dtype, this snippet pads none")
        return np.ascontiguousarray(np.moveaxis(img, 2, 0) if img.ndim == 3 else img)


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane, on the image grid: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], image: tuple[int, int], mode: str, classes: list[str]):
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *image)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over image pixels [y0, y1) x [x0, x1), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the file; semantic: 1-based index of the object's
        name in `classes`."""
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
    if len(src.urls) != 1 or _member(src.urls[0]) is not None:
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
    images = _pick(names, params.get("images"), "images", "the TIFFs, e.g. 'folder/*.tiff'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, each named like the image it annotates, e.g. 'folder/*.xml'", url)
    lone = sorted(set(xmls) - set(images))
    if lone:
        raise ValueError(f"{url}: {len(lone)} of the {len(xmls)} XMLs that params.annotations "
                         f"{params.get('annotations')!r} matches have no image of their file name among the "
                         f"{len(images)} that params.images {params.get('images')!r} matches ({_cut(lone)}). A "
                         "plane is an XML and the image of its name. The zip holds: " + _offers(names))
    stems = sorted(xmls)        # the planes; an image without an XML is none
    first = f"{url}::{images[stems[0]]}"
    file_shape, dtype, _ = _tiff(zf.read(images[stems[0]]), first, False)
    if mode is None:
        return _Images(zf, url, [images[stem] for stem in stems], (file_shape, dtype))
    image = (file_shape[0], file_shape[1])
    # every XML, in the order the zip stores them (a run of small members is a few blocks read once)
    boxes: dict[str, list[Box]] = {}
    for stem in sorted(stems, key=lambda s: zf.getinfo(xmls[s]).header_offset):
        name = f"{url}::{xmls[stem]}"
        size, raw = _voc(zf.read(xmls[stem]), name)
        boxes[stem] = _place(raw, _factor(image, size, name), image, name)
    used = Counter(label for stem in stems for label, *_ in boxes[stem])
    offer = _cut([f"{label!r} ({n})" for label, n in sorted(used.items())])
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. The XMLs matched by "
                         f"{params.get('annotations')!r} use, with their object counts: {offer}")
    unknown = [label for label in sorted(used) if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. The XMLs matched by "
                         f"{params.get('annotations')!r} use, with their object counts: {offer}")
    most = max(stems, key=lambda s: len(boxes[s]))
    if len(boxes[most]) > 65535:
        raise ValueError(f"{url}::{xmls[most]}: {len(boxes[most])} objects exceed uint16 ids")
    return _Boxes([boxes[stem] for stem in stems], image, mode, classes)
