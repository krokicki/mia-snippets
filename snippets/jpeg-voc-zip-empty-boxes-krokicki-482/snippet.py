"""JPEG images, each with a Pascal VOC XML of its name, members of one zip: one image per z plane, and its
`<object>` boxes rasterised on the same plane. A box of zero width or height is left out, not an error.

A box covers the pixels [ymin, ymax) x [xmin, xmax). One whose xmin equals its xmax, or whose ymin equals its
ymax, therefore covers no pixel: it is not painted, the other boxes of its file keep their object numbers, and
open counts such boxes (the array of boxes carries them as `empty_boxes`, and the error that lists the class
names lists them too).

An array has one shape. The XMLs state their images' `<size>`, and this snippet reads all of them at open, so it
knows every height and width before any pixel. With `params.size` the array is the images of exactly that size
and nothing is added to them. Without it every plane is a canvas, the largest `<size>` height and the largest
`<size>` width among the array's XMLs: a file sits unchanged at the top left of its plane (file pixel (y, x) is
plane pixel (y, x)) and the rest of the plane is 0. Nothing is cropped or resampled.

The one url names the zip. `params.images` and `params.annotations` are member patterns that must match the same
file names (without extension); the sorted names are the z planes. Without `params.boxes` the array is the
images (a colour JPEG's samples as c); with it the array is the boxes, filled with an object number (`instance`)
or a class id (`semantic`). `open_array` reads the zip's directory, every matched XML and, for images, the first
JPEG's header; `read` inflates and decodes the images it is asked for, and none for a region that lies on the
fill.
"""
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BufferedReader, RawIOBase
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
GLOB_CHARS = "*?["
SHOWN = 40                  # folders, file names, sizes or empty boxes listed in an error before it is cut
CLASSES_SHOWN = 500         # ... and class names: the binding has to list every one of them
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
KINDS = {1: "grey", 3: "colour"}
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# 1-based <object> number in its file; class name; xmin, ymin, xmax, ymax cut to the image; the area of the box
# as the XML gives it
Box = tuple[int, str, int, int, int, int, int]


def _open(url: str, io: IO) -> BinaryIO:
    """The zip at `url` as a file: read by range when it can be, else staged whole (a deflated inner zip)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url` with its directory read. A server that ignores Range says so at the first read, which is
    the directory's: the zip is then staged whole, and every later `_open` of it is that file."""
    fh = _open(url, io)
    try:
        # zipfile reads the directory and a member in many small pieces; one buffer of a block serves a run of XMLs
        return ZipFile(BufferedReader(fh, 1 << 20) if isinstance(fh, RawIOBase) else fh)
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _member(fh: BinaryIO, info: ZipInfo, name: str) -> bytes:
    """A zip member's bytes, inflated if need be, with their length and CRC-32 checked against the zip's
    directory. The local header and the data are one read (`io` fetches the 1 MiB blocks a read lies in, the
    missing ones in one request)."""
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are "
                         "read")
    want = info.compress_size
    fh.seek(info.header_offset)
    got = fh.read(30 + len(info.filename.encode()) + SLACK + want)      # short at the end of the zip
    if len(got) < 30 or got[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    name_len, extra_len = struct.unpack("<2H", got[26:30])
    start = 30 + name_len + extra_len
    if start + want > len(got):         # an extra field longer than SLACK: read where the header points
        fh.seek(info.header_offset + start)
        stored = fh.read(want)
    else:
        stored = got[start:start + want]
    if len(stored) != want:
        raise ValueError(f"{name}: the zip ends before the member's data does")
    # at most one byte more than the directory says is inflated, so a wrong size is seen and not held in memory
    data = (zlib.decompressobj(-15).decompress(stored, info.file_size + 1)
            if info.compress_type == ZIP_DEFLATED else stored)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise ValueError(f"{name}: the member's data does not have the length and CRC-32 of the zip's directory")
    return data


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/b/img-01.JPG` and `c/img-01.xml` give img-01."""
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


def _size_offers(sizes: list[tuple[int, int]]) -> str:
    """What the XMLs offer `params.size`: each <size> as [height, width] with its file count, the most frequent
    first."""
    count = Counter(sizes)
    return _cut([f"[{ny}, {nx}] ({n})" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))])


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


def _voc(data: bytes, name: str, member: str) -> tuple[tuple[int, int], list[Box], list[str], list[str]]:
    """Of a Pascal VOC annotation: (height, width) from <size>; the <object> boxes that hold a pixel, in file
    order; the <name> of every <object>; and the boxes of zero width or height, each described for a person
    (`member` names the file there).

    A box covers the pixels [ymin, ymax) x [xmin, xmax). One with xmin = xmax or ymin = ymax covers none and is
    left out: it is in the last list and not among the boxes, whose object numbers stay those of the file. A box
    is cut to the image: its part beyond an edge is no pixel of the file. A box whose max is below its min, and
    one of some width and height that lies wholly outside the image, raise."""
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
    labels: list[str] = []
    empty: list[str] = []
    for number, obj in enumerate(root.findall("object"), 1):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {number} has no <name>")
        labels.append(label)
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, name) for t in ("xmin", "ymin", "xmax", "ymax"))
        said = f"box {number} ({label!r}, x {x0}..{x1}, y {y0}..{y1})"
        if x1 < x0 or y1 < y0:
            raise ValueError(f"{name}: {said} has a max below its min; this snippet does not guess which corners "
                             "were meant")
        if x1 == x0 or y1 == y0:
            empty.append(f"{member} {said}")
            continue
        cut = (max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny))
        if cut[0] >= cut[2] or cut[1] >= cut[3]:
            raise ValueError(f"{name}: {said} lies outside the {nx}x{ny} (width x height) image")
        boxes.append((number, label, *cut, (x1 - x0) * (y1 - y0)))
    return (ny, nx), boxes, labels, empty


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
    """One file per z plane, each plane a canvas of zeros with the file at its top left."""
    access = "plane"            # a y/x region that meets the image costs its whole file
    voxel_size_nm = None        # a JPEG's density is a print size, and VOC XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, sizes: list[tuple[int, int]]) -> None:
        self._sizes = sizes     # (height, width) of each plane's file, from its XML's <size>
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` (([c,] y, x)) of plane k. A region that holds no row or no column of the file is fill
        and is answered without reading the file."""
        ny, nx = self._sizes[k]
        rows, cols = np.arange(self.shape[-2])[idx[-2]], np.arange(self.shape[-1])[idx[-1]]
        if not (np.any(rows < ny) and np.any(cols < nx)):
            return np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx]
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1][idx]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], idx).copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)     # a copy, as the single plane above: the plane kept is never handed out


class _Images(_Stack):
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, fh: BinaryIO, url: str, infos: list[ZipInfo], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        super().__init__(sizes)
        self._fh, self._url, self._infos = fh, url, infos
        # the first file's header, from its bytes as the zip stores them: nothing is decoded at open
        self._samples = self._check(0, _member(fh, infos[0], self._name(0)))
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(infos), *((3,) if self._samples == 3 else ()), *canvas)
        self.dtype = np.dtype("uint8")

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._infos[k].filename}"

    def _check(self, k: int, data: bytes) -> int:
        """The sample count of file k from its header, whose height and width must be what its XML's <size>
        says."""
        ny, nx, samples = _jpeg_header(data, self._name(k))
        if samples not in KINDS:
            raise ValueError(f"{self._name(k)}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != self._sizes[k]:
            raise ValueError(f"{self._name(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._sizes[k][0]}x{self._sizes[k][1]}; the planes and the boxes are placed "
                             "by <size>, so the two must agree")
        return samples

    def _build(self, k: int) -> np.ndarray:
        data = _member(self._fh, self._infos[k], self._name(k))
        samples = self._check(k, data)
        if samples != self._samples:
            raise ValueError(f"{self._name(k)}: a {KINDS[samples]} JPEG, but the array's first file, "
                             f"{self._name(0)}, is {KINDS[self._samples]}; all files of one array must agree")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        ny, nx = self._sizes[k]
        if img.dtype != self.dtype or img.shape != ((ny, nx, 3) if samples == 3 else (ny, nx)):
            raise ValueError(f"{self._name(k)}: decoded as {img.dtype} {img.shape}, not the {self.dtype} "
                             f"{KINDS[samples]} image of {ny}x{nx} (height x width) its header states")
        plane = np.zeros(self.shape[1:], self.dtype)
        if samples == 3:
            plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        else:
            plane[:ny, :nx] = img
        return plane


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], sizes: list[tuple[int, int]], canvas: tuple[int, int], mode: str,
                 classes: list[str], empty: list[str]):
        super().__init__(sizes)
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.empty_boxes = empty    # the boxes of zero width or height, which no plane holds, counted at open
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the file; semantic: 1-based index of the object's
        name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for number, label, x0, y0, x1, y1, _ in sorted(self._boxes[k], key=lambda box: -box[6]):   # a stable sort
            plane[y0:y1, x0:x1] = number if self._mode == "instance" else self._ids[label]
        return plane


def _member_of(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, size = params.get("boxes"), params.get("classes"), params.get("size")
    if len(src.urls) != 1 or any(ch in (_member_of(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their XMLs (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.annotations")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out "
                         f"for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    if size is not None and not (isinstance(size, list) and len(size) == 2
                                 and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers: the <size> of the "
                         f"images the array holds (leave it out for all images on one canvas), got {size!r}")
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
    # every XML, in the order the zip stores them (a run of small members is a few blocks read once)
    parsed: dict[str, tuple[tuple[int, int], list[Box], list[str], list[str]]] = {}
    for stem in sorted(images, key=lambda s: zf.getinfo(xmls[s]).header_offset):
        parsed[stem] = _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}", xmls[stem])    # zipfile checks the CRC
    stems = sorted(images)
    if size is not None:
        stems = [stem for stem in stems if parsed[stem][0] == tuple(size)]
        if not stems:
            raise ValueError(f"params.size {size} is the <size> of no XML matched by {params.get('annotations')!r}"
                             f". Their <size>s, as [height, width] with the number of files: "
                             f"{_size_offers([p[0] for p in parsed.values()])}")
    sizes = [parsed[stem][0] for stem in stems]
    canvas = (max(ny for ny, _ in sizes), max(nx for _, nx in sizes))
    if mode is None:
        # the images are read through a file of their own: exact reads, where the ZipFile's buffer would read on
        return _Images(_open(url, io), url, [zf.getinfo(images[stem]) for stem in stems], sizes, canvas)
    boxes = [parsed[stem][1] for stem in stems]
    used = Counter(label for stem in stems for label in parsed[stem][2])
    empty = [said for stem in stems for said in parsed[stem][3]]
    offer = (f"The {len(stems)} XMLs of the array use, with their object counts: "
             + _cut([f"{label!r} ({n})" for label, n in sorted(used.items())], CLASSES_SHOWN)
             + ". Boxes of zero width or height, which hold no pixel and are left out of the planes: "
             f"{len(empty)} of the {sum(used.values())}" + (f" ({_cut(empty)})" if empty else ""))
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. {offer}")
    unknown = [label for label in sorted(used) if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {_cut([repr(u) for u in unknown], CLASSES_SHOWN)}, "
                         f"which the XMLs use. {offer}")
    most = max(range(len(stems)), key=lambda k: len(parsed[stems[k]][2]))
    if len(parsed[stems[most]][2]) > 65535:
        raise ValueError(f"{url}::{xmls[stems[most]]}: {len(parsed[stems[most]][2])} objects exceed uint16 ids")
    return _Boxes(boxes, sizes, canvas, mode, classes, empty)
