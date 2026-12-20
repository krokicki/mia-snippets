"""JPEG images in one folder of a zip and a Pascal VOC XML per image in another, paired by file name: one image
per z plane, and the XML's `<object>` boxes rasterised on the same plane, where boxes may reach past their image
or lie wholly outside it.

The one url names the zip. `params.images` and `params.annotations` are member patterns; a plane is a file name
(without folder and extension) that both match, in sorted order. A name only one of them matches raises and is
named, unless `params.unpaired` is `drop`. Without `params.boxes` the array is the images (a colour JPEG's
samples as c); with it the array is the boxes, filled with an object number (`instance`) or a class id
(`semantic`). A corner is moved outwards to a whole pixel (min down, max up), so a box covers every pixel it
touches.

A box that reaches past its image is cut to it, and `params.overhang` declares the largest number of pixels by
which any does; a box that keeps no pixel (no area, or wholly outside) is left out, the other objects keeping
their numbers, and `params.empty_boxes` declares how many there are. Open raises on other numbers and says what
the files hold.

The grid of a plane is its XML's `<size>`, and an array has one. Where the XMLs state several, open raises with
the sizes and their file counts, and `params.size` chooses the files of one. `open_array` reads the zip's
directory, every paired XML and, for images, the first JPEG's header; `read` decodes the images it is asked for.
"""
import math
import zlib
from bisect import bisect_right
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
UNPAIRED = ("drop",)
GLOB_CHARS = "*?["
SHOWN = 40          # folders, names or classes listed in an error before it is cut
EMPTY_SHOWN = 100   # boxes without a pixel listed in an error before it is cut
OVER_SHOWN = 12     # the furthest overhanging boxes listed in an error
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# an <object> as its file states it: class name; xmin, ymin, xmax, ymax
Obj = tuple[str, float, float, float, float]
# a box that keeps pixels: its 1-based object number in its file, class name; xmin, ymin, xmax, ymax as whole
# pixels cut to the image
Box = tuple[int, str, int, int, int, int]


class _Zip:
    """The zip at `url`: its directory, and its members read one at a time, each as the bytes it takes up in the
    zip. The zip is read by range when it can be, so a member costs the 1 MiB blocks of `io` it lies in and
    members that lie together share them; else it is staged whole (a deflated inner zip, a server without
    Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)
        except NeedsFetch:
            self._fh = open(io.fetch(url), "rb")
        zf = ZipFile(self._fh)                      # reads the directory at the end of the file, no member
        self._info = {info.filename: info for info in zf.infolist()}
        # where each member's local header starts; a member ends where the next one starts, the last at the directory
        self._starts = sorted({info.header_offset for info in self._info.values()} | {zf.start_dir})
        # the data files: no folder entries and none of the files macOS's Finder adds to a zip (the __MACOSX/ tree
        # of AppleDouble `._<name>` twins, .DS_Store), which carry the names and extensions of real files
        self.names = [n for n in self._info if not n.endswith("/") and not n.startswith("__MACOSX/")
                      and not n.rpartition("/")[2].startswith("._") and n.rpartition("/")[2] != ".DS_Store"]

    def offset(self, member: str) -> int:
        return self._info[member].header_offset

    def read(self, member: str) -> bytes:
        """The member's bytes, inflated, with length and CRC checked against the directory."""
        info, name = self._info[member], f"{self.url}::{member}"
        if info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            raise ValueError(f"{name}: an encrypted member or a compression method other than stored and deflate "
                             f"(method {info.compress_type}); this snippet reads neither")
        start = info.header_offset
        self._fh.seek(start)
        raw = self._fh.read(self._starts[bisect_right(self._starts, start)] - start)
        at = 30 + int.from_bytes(raw[26:28], "little") + int.from_bytes(raw[28:30], "little")
        body = raw[at:at + info.compress_size]
        if raw[:4] != b"PK\x03\x04" or len(body) != info.compress_size:
            raise ValueError(f"{name}: no zip member of {info.compress_size} bytes at offset {start} of the zip")
        try:
            data = body if info.compress_type == ZIP_STORED else zlib.decompress(body, -15)
        except zlib.error as e:
            raise ValueError(f"{name}: the member does not inflate ({e})") from None
        if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
            raise ValueError(f"{name}: the member's bytes do not have the length and CRC the zip's directory gives")
        return data


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/JPEGImages/2_36.jpg` and `a/Annotations/2_36.xml`
    give 2_36."""
    base = name.rpartition("/")[2]
    stem, dot, _ = base.rpartition(".")
    return stem if dot and stem else base


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _offers(names: list[str], exts: tuple[str, ...]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count. Only
    the files of the extensions `exts`, where the zip has any."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    wanted = {pattern: n for pattern, n in count.items() if pattern.rpartition(".")[2].lower() in exts}
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted((wanted or count).items())])


def _pick(names: list[str], pattern: object, param: str, what: str, exts: tuple[str, ...], url: str
          ) -> dict[str, str]:
    """The members `pattern` matches, by stem. A missing pattern, one that matches nothing and one that matches
    two files of one stem raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names, exts)}")
    by_stem: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _stem(name) in by_stem:
            raise ValueError(f"params.{param} {pattern!r} matches two files named {_stem(name)!r} "
                             f"({by_stem[_stem(name)]}, {name}); the planes are told apart by file name, so one "
                             f"array holds one folder. {url} holds: {_offers(names, exts)}")
        by_stem[_stem(name)] = name
    if not by_stem:
        raise ValueError(f"params.{param} {pattern!r} matches no member of {url}, which holds: "
                         + _offers(names, exts))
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


def _voc(data: bytes, name: str) -> tuple[tuple[int, int], list[Obj]]:
    """(height, width) from <size> and the <object>s of a Pascal VOC annotation as the file states them, in file
    order; none for a file without <object>."""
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
    objects: list[Obj] = []
    for obj in root.findall("object"):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {len(objects) + 1} has no <name>")
        bb = obj.find("bndbox")
        said = f"{name} object {len(objects) + 1}"
        x0, y0, x1, y1 = (_number(bb, t, said) for t in ("xmin", "ymin", "xmax", "ymax"))
        objects.append((label, x0, y0, x1, y1))
    return (ny, nx), objects


def _placed(files: list[tuple[str, list[Obj]]], ny: int, nx: int
            ) -> tuple[list[list[Box]], list[str], list[tuple[int, str]]]:
    """The objects of every file (its member name, its objects) on the ny x nx grid: per file the boxes that keep
    pixels; a line for every box that keeps none; (pixels past the image, a line) for every box that overhangs.

    A corner is moved outwards to a whole pixel, xmin and ymin down, xmax and ymax up, so a box covers every pixel
    it touches, and the box is then cut to the image: its part beyond an edge is no pixel of the file. A box
    without area as the file states it, or with nothing left after the cut, is in no plane; the objects after it
    keep their numbers."""
    placed: list[list[Box]] = []
    empty: list[str] = []
    over: list[tuple[int, str]] = []
    for member, objects in files:
        boxes: list[Box] = []
        for number, (label, x0, y0, x1, y1) in enumerate(objects, 1):
            said = f"{member} object {number} ({label!r}, xmin {x0:g}, ymin {y0:g}, xmax {x1:g}, ymax {y1:g})"
            if not (x0 < x1 and y0 < y1):
                empty.append(f"{said}: no area")
                continue
            a, b, c, d = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
            cut = (max(a, 0), max(b, 0), min(c, nx), min(d, ny))
            if not (cut[0] < cut[2] and cut[1] < cut[3]):
                empty.append(f"{said}: wholly outside the image")
                continue
            past = max(-a, c - nx, -b, d - ny)
            if past > 0:
                over.append((past, f"{member} object {number} ({label!r}) by {past} px: pixel edges x {a}..{c}, "
                                   f"y {b}..{d}"))
            boxes.append((number, label, *cut))
        placed.append(boxes)
    return placed, empty, over


def _declared(overhang: int | None, empty_boxes: int | None, n_files: int, total: int, empty: list[str],
              over: list[tuple[int, str]], ny: int, nx: int) -> list[str]:
    """What params.empty_boxes and params.overhang say against what the files hold: a sentence for each that is
    not the number the files give."""
    wrong: list[str] = []
    if len(empty) != (empty_boxes or 0):
        wrong.append(f"params.empty_boxes is {empty_boxes!r}, but the {n_files} XMLs hold {len(empty)} box(es) "
                     f"with no pixel on their image ({nx} wide and {ny} high), among {total} boxes"
                     + (f": {_cut(empty, EMPTY_SHOWN)}" if empty else "")
                     + ". Such a box (without area, or wholly outside the image) is left out, the other objects "
                     f"keeping their object numbers. Set params.empty_boxes to {len(empty)} to say that these are "
                     "left out" + ("" if empty else " (or drop it)"))
    most = max((past for past, _ in over), default=0)
    if most != (overhang or 0):
        by_px = Counter(past for past, _ in over)
        files = len({line.partition(" object ")[0] for _, line in over})
        furthest = [line for _, line in sorted(over, key=lambda o: -o[0])]      # stable: file order within a tie
        wrong.append(f"params.overhang is {overhang!r}, but {len(over)} of the {total} boxes, in {files} of the "
                     f"{n_files} XMLs, reach past their image ({nx} wide and {ny} high, x 0..{nx}, y 0..{ny})"
                     + (f", by {most} px at most (px past the edge: boxes) "
                        + ", ".join(f"{px}: {n}" for px, n in sorted(by_px.items()))
                        + f". The furthest: {_cut(furthest, OVER_SHOWN)}" if over else "")
                     + f". Such a box is cut to its image. Set params.overhang to {most}, the largest overhang "
                     "in pixels" + ("" if over else " (or drop it)"))
    return wrong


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

    def __init__(self, zf: _Zip, members: list[str], size: tuple[int, int], boxed: list[bool]):
        super().__init__()
        self._zip, self._url, self._members, self._size, self._boxed = zf, zf.url, members, size, boxed
        samples = self._check(0, _jpeg_header(zf.read(members[0]), self._name(0)))
        self._samples = samples
        self.axes = "zcyx" if samples == 3 else "zyx"
        self.shape = (len(members), *((3,) if samples == 3 else ()), *size)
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
        if (ny, nx) != self._size:
            raise ValueError(f"{self._name(k)}: the JPEG is {ny}x{nx} (height x width) but the <size> of its XML "
                             f"says {self._size[0]}x{self._size[1]}; the grid and the boxes are placed by <size>, "
                             "so the two must agree")
        if self._boxed[k] and orientation not in (None, 1):
            raise ValueError(f"{self._name(k)}: Exif orientation {orientation}, so the stored pixels are turned "
                             "against the picture as a viewer shows it; this snippet cannot tell which of the two "
                             "the box coordinates of its XML mean")
        return samples

    def _build(self, k: int) -> np.ndarray:
        data = self._zip.read(self._members[k])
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
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the pixels a box keeps on the
        image), so the smaller of two overlapping boxes is on top; file order breaks ties, the later box on top.
        instance: the object's 1-based number in the file; semantic: 1-based index of its name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for number, label, x0, y0, x1, y1 in sorted(self._boxes[k], key=lambda b: -(b[4] - b[2]) * (b[5] - b[3])):
            plane[y0:y1, x0:x1] = number if self._mode == "instance" else self._ids[label]
        return plane


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, unpaired = params.get("boxes"), params.get("classes"), params.get("unpaired")
    size, overhang, empty_boxes = params.get("size"), params.get("overhang"), params.get("empty_boxes")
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
    for key, value in (("overhang", overhang), ("empty_boxes", empty_boxes)):
        if value is None:
            continue
        if mode is None:
            raise ValueError(f"params.{key} is given without params.boxes: it says something about the boxes, and "
                             "an array of images takes none of them. Drop it, or set boxes to one of "
                             f"{BOX_MODES} for the array of boxes")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"params.{key} must be a whole number of "
                             f"{'pixels' if key == 'overhang' else 'boxes'}, 0 or more, got {value!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width], two whole numbers as the XMLs' <size> states them, "
                         f"got {size!r}")
    url = src.urls[0]
    zf = _Zip(url, io)
    names = zf.names
    images = _pick(names, params.get("images"), "images", "the JPEGs, e.g. 'folder/JPEGImages/*.jpg'",
                   ("jpg", "jpeg"), url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. 'folder/Annotations/*.xml'",
                 ("xml",), url)
    stems = sorted(set(images) & set(xmls))
    lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
    if (lone_images or lone_xmls) and (unpaired is None or not stems):
        raise ValueError(f"{url}: params.images and params.annotations do not match the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}); "
                         f"{len(stems)} names have both. A plane is an image and the XML of its name. Set "
                         "params.unpaired to 'drop' (on the images and on their boxes alike) to leave the files "
                         "without a partner out, or change the patterns. The zip holds: "
                         + _offers(names, ("jpg", "jpeg", "xml")))
    # every paired XML, in the order the zip stores them (a run of small members is a few blocks, read once)
    parsed: dict[str, tuple[tuple[int, int], list[Obj]]] = {}
    for stem in sorted(stems, key=lambda s: zf.offset(xmls[s])):
        parsed[stem] = _voc(zf.read(xmls[stem]), f"{url}::{xmls[stem]}")
    sizes = Counter(parsed[stem][0] for stem in stems)
    offer = ", ".join(f"[{ny}, {nx}] ({n} files, e.g. {next(s for s in stems if parsed[s][0] == (ny, nx))})"
                      for (ny, nx), n in sorted(sizes.items()))
    if size is None and len(sizes) > 1:
        raise ValueError(f"{url}: the {len(stems)} XMLs matched by {params.get('annotations')!r} state {len(sizes)} "
                         f"image sizes, and an array has one. Set params.size to [height, width] (on the images "
                         f"and on their boxes alike) for the files of one size, one array per size. <size> as "
                         f"[height, width], with file counts: {offer}")
    if size is not None and tuple(size) not in sizes:
        raise ValueError(f"{url}: no XML matched by {params.get('annotations')!r} states the <size> params.size "
                         f"{size} ([height, width]). <size> as [height, width], with file counts: {offer}")
    ny, nx = tuple(size) if size is not None else next(iter(sizes))
    stems = [stem for stem in stems if parsed[stem][0] == (ny, nx)]
    objects = [parsed[stem][1] for stem in stems]
    if mode is None:
        return _Images(zf, [images[stem] for stem in stems], (ny, nx), [bool(o) for o in objects])
    wrong: list[str] = []
    total = sum(len(o) for o in objects)
    used = Counter(label for file in objects for label, *_ in file)
    counts = _cut([f"{label!r} ({n})" for label, n in used.items()]) or "no object at all"
    uses = (f"The {len(stems)} XMLs matched by {params.get('annotations')!r}"
             + (f" with <size> {[ny, nx]}" if len(sizes) > 1 else "")
             + f" use these <name>s, with their object counts: {counts}")
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        wrong.append(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a list "
                     f"of distinct names in class id order, got {classes!r}. {uses}")
        classes = list(used)
    elif unknown := [label for label in used if label not in classes]:
        wrong.append(f"params.classes {classes} lacks {unknown}, which the XMLs use. {uses}")
    placed, empty, over = _placed([(xmls[stem], parsed[stem][1]) for stem in stems], ny, nx)
    wrong += _declared(overhang, empty_boxes, len(stems), total, empty, over, ny, nx)
    if wrong:
        raise ValueError(f"{url}: " + " ALSO: ".join(wrong))
    most = max(range(len(stems)), key=lambda k: len(objects[k]))
    if len(objects[most]) > 65535:
        raise ValueError(f"{url}::{xmls[stems[most]]}: {len(objects[most])} objects exceed uint16 ids")
    return _Boxes(placed, (ny, nx), mode, classes)
