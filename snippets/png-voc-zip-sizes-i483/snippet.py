"""PNG images of differing height and width, each with a Pascal VOC XML of its name, members of one zip: one
image per z plane, and its `<object>` boxes rasterised on the same plane.

An array has one shape and the images have several, so `params.size` says which images the array holds:
`[height, width]` takes the files whose XML states that `<size>`, each plane then being exactly its file, and
`canvas` takes all of them on planes of the largest `<size>` height and width, each file unchanged at the top
left of its plane (file pixel (y, x) is plane pixel (y, x)) with 0 beyond it. Nothing is cropped or resampled.
The snippet reads every matched XML at open, so it knows the sizes itself: left out where they differ, `size`
raises with each size and its file count.

The one url names the zip. `params.images` and `params.annotations` are member patterns that must match the same
file names (without extension); the sorted names of the chosen size are the z planes. Without `params.boxes` the
array is the images (an RGB PNG's samples as c); with it the array is the boxes, filled with an object number
(`instance`) or a class id (`semantic`). `open_array` reads the zip's directory, every matched XML and, for
images, the first PNG's header; `read` decodes the images it is asked for.
"""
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
CANVAS = "canvas"
GLOB_CHARS = "*?["
SHOWN = 40          # folders or file names listed in an error before it is cut
SHOWN_CLASSES = 300     # class names and sizes: the binding copies them from the error, so they are not cut early
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26       # the signature, the IHDR chunk's length and type, and its fields up to the colour type
COLOUR_TYPES = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
SAMPLES = {0: 1, 2: 3}      # the colour types this snippet reads, and their samples per pixel

# class name; xmin, ymin, xmax, ymax cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, int]
# height, width, bit depth, colour type: what a PNG's IHDR says
Header = tuple[int, int, int, int]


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
    """A member's file name without its folder and extension: `a/b/G001-001.png` and `c/G001-001.xml` give
    G001-001."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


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


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Box]]:
    """(height, width) from <size> and the <object> boxes of a Pascal VOC annotation, in file order. A box is cut
    to the image: its part beyond an edge is no pixel of the file. One that keeps no pixel raises. <filename>,
    <path> and <folder> are not read: they name the file the annotator had, not the zip's member."""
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
        x0, y0, x1, y1 = (_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{name}: box {len(boxes) + 1} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) is empty or "
                             f"lies outside the {nx}x{ny} (width x height) image")
        boxes.append((label, *cut, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes


def _png_header(data: bytes, name: str) -> Header:
    """(height, width, bit depth, colour type) from a PNG's IHDR, which is its first chunk; nothing is decoded.
    Anything but 8- or 16-bit grey or RGB raises, saying what the file is."""
    if data[:8] != PNG_MAGIC:
        raise ValueError(f"{name} is not a PNG (starts {data[:4]!r})")
    if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
    nx, ny = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    depth, colour = data[24], data[25]
    if colour not in SAMPLES or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth}-bit {COLOUR_TYPES.get(colour, f'colour type {colour}')} PNG; this "
                         "snippet reads 8- and 16-bit grey and RGB PNGs only (no palette, no alpha, no 1-, 2- or "
                         "4-bit samples)")
    return ny, nx, depth, colour


def _kind(depth: int, colour: int) -> str:
    return f"{depth}-bit {COLOUR_TYPES[colour]}"


class _Stack:
    """One file per z plane, each plane a canvas of zeros with the file at its top left (the canvas is the
    file's own size when the array holds one size)."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # a PNG's pHYs is a print density, and VOC XML has none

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
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) for RGB ones (c = R, G, B)."""

    def __init__(self, zf: ZipFile, url: str, members: list[str], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        super().__init__()
        self._zip, self._url, self._members, self._sizes = zf, url, members, sizes
        with zf.open(members[0]) as fh:     # the start of the member only: a deflated one is inflated that far
            head = fh.read(PNG_HEAD)
        self._depth, self._colour = self._check(0, _png_header(head, self._name(0)))
        rgb = SAMPLES[self._colour] == 3
        self.axes = "zcyx" if rgb else "zyx"
        self.shape = (len(members), *((3,) if rgb else ()), *canvas)
        self.dtype = np.dtype("uint8" if self._depth == 8 else "uint16")

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _check(self, k: int, found: Header) -> tuple[int, int]:
        """(bit depth, colour type) of file k, whose height and width must be what its XML's <size> says."""
        ny, nx, depth, colour = found
        if (ny, nx) != self._sizes[k]:
            raise ValueError(f"{self._name(k)}: the PNG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._sizes[k][0]}x{self._sizes[k][1]}; the planes and the boxes are placed "
                             "by <size>, so the two must agree")
        return depth, colour

    def _build(self, k: int) -> np.ndarray:
        data = self._zip.read(self._members[k])     # zipfile inflates the member and checks its CRC
        kind = self._check(k, _png_header(data, self._name(k)))
        if kind != (self._depth, self._colour):
            raise ValueError(f"{self._name(k)}: a {_kind(*kind)} PNG, but the array's first file is "
                             f"{_kind(self._depth, self._colour)}; all files of one array must agree")
        img = np.asarray(imagecodecs.png_decode(data))
        ny, nx = self._sizes[k]
        rgb = SAMPLES[self._colour] == 3
        if img.dtype != self.dtype or img.shape != ((ny, nx, 3) if rgb else (ny, nx)):
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{self._name(k)}: decoded as {img.dtype} {img.shape}, not the {self.dtype} "
                             f"{(ny, nx, 3) if rgb else (ny, nx)} its header announces (a transparency chunk?); "
                             "this snippet reads plain grey and RGB PNGs only")
        if not rgb and (ny, nx) == self.shape[1:]:
            return img
        if rgb and (ny, nx) == self.shape[2:]:
            return np.ascontiguousarray(np.moveaxis(img, 2, 0))
        plane = np.zeros(self.shape[1:], self.dtype)
        if rgb:
            plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        else:
            plane[:ny, :nx] = img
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


def _choose(size: object, sizes: list[tuple[int, int]], stems: list[str], where: str) -> list[int]:
    """The planes `params.size` takes, as indices into the sorted files: those of one <size>, or all of them
    (`canvas`, or no `size` where the XMLs state one size). Anything else raises with the sizes and their file
    counts."""
    count = Counter(sizes)
    first = {s: stems[sizes.index(s)] for s in count}
    offer = _cut([f"[{ny}, {nx}] ({n} files, the first {first[ny, nx]})"
                  for (ny, nx), n in sorted(count.items(), key=lambda item: (-item[1], item[0]))], SHOWN_CLASSES)
    how = (f"`size: [height, width]` takes the files of one size as they are, one array per size; `size: "
           f"{CANVAS}` takes all of them, each at the top left of a plane of the largest height and width "
           f"({max(ny for ny, _ in count)}x{max(nx for _, nx in count)}), 0 beyond the file. The <size> "
           f"(height, width) of the XMLs matched by {where}: {offer}")
    if size is None:
        if len(count) > 1:
            raise ValueError(f"params.size is required here: the images are of {len(count)} sizes and an array "
                             f"has one shape. {how}")
        return list(range(len(sizes)))
    if size == CANVAS:
        return list(range(len(sizes)))
    if not (isinstance(size, (list, tuple)) and len(size) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) for n in size)):
        raise ValueError(f"params.size must be [height, width] or '{CANVAS}', got {size!r}. {how}")
    chosen = [k for k, s in enumerate(sizes) if s == tuple(size)]
    if not chosen:
        raise ValueError(f"params.size {list(size)} is the <size> of no XML. {how}")
    return chosen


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
    images = _pick(names, params.get("images"), "images", "the PNGs, e.g. 'folder/*.png'", url)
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
    chosen = _choose(params.get("size"), [parsed[stem][0] for stem in stems], stems,
                     f"{params.get('annotations')!r}")
    sizes = [parsed[stems[k]][0] for k in chosen]
    canvas = (max(ny for ny, _ in sizes), max(nx for _, nx in sizes))
    if mode is None:
        return _Images(zf, url, [images[stems[k]] for k in chosen], sizes, canvas)
    boxes = [parsed[stems[k]][1] for k in chosen]
    # the names of every matched XML, whatever its size: one list then gives the arrays of all sizes the same ids
    every = Counter(label for stem in stems for label, *_ in parsed[stem][1])
    offer = (f"The XMLs matched by {params.get('annotations')!r} (of every size) use, with their object counts: "
             + _cut([f"{label!r} ({n})" for label, n in sorted(every.items())], SHOWN_CLASSES))
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. {offer}")
    used = sorted({label for file in boxes for label, *_ in file})
    unknown = [label for label in used if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs of this array use. {offer}")
    most = max(range(len(boxes)), key=lambda k: len(boxes[k]))
    if len(boxes[most]) > 65535 or len(classes) > 65535:
        raise ValueError(f"{url}::{xmls[stems[chosen[most]]]}: {len(boxes[most])} objects in one file, or "
                         f"{len(classes)} classes, exceed uint16 ids")
    return _Boxes(boxes, canvas, mode, classes)
