"""Numbered JPEG images, or the XML box annotations beside them, chosen by glob (zip members, an HTTP directory)
or listed one by one, stacked along z, one file per plane. A box that reaches past the edge of its image is cut
to the image.

An image keeps its samples: an RGB JPEG is three `c` planes. An annotation file is VOC-like XML without
`<size>`: `<annotation>` holding `<object>`s with a class in `<label>` (or `<name>`) and a `<bndbox>` of
xmin/ymin/xmax/ymax, whole or fractional. It becomes a label plane on the grid of the JPEG of the same name, read
from that JPEG's header, with every box filled: by a per-file object id (`boxes: instance`) or by the 1-based
index of its class in `classes` (`boxes: semantic`). The part of a box outside the JPEG is no pixel of the file
and is dropped; a box of which nothing is left raises. A file without `<object>` is an all-background plane.

The kind is taken from the first file's leading bytes. `numbers` / `skip` pick the files of one array by file
number, for a set whose images come in several shapes that the names do not tell apart. `open_array` reads the
first file (and, for annotations, its JPEG) without decoding pixels; `read` gets the rest.
"""
import math
import re
from collections import Counter
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
SHOWN = 40          # class strings listed in an error before it is cut
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Box = tuple[str, float, float, float, float]        # class; xmin, ymin, xmax, ymax as the file gives them
Rect = tuple[int, int, int, int, int]               # 1-based object number; x0, y0, x1, y1 in pixels of the image


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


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


def _jpeg_header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) from the segments before the scan; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file: header={data[:4]!r}")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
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
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit grey "
                                 "or 3-component JPEGs only")
            return ((ny, nx) if ns == 1 else (ny, nx, ns)), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _corners(bb: ElementTree.Element | None, number: int, url: str) -> tuple[float, float, float, float]:
    """xmin, ymin, xmax, ymax of one <bndbox> as the file gives them."""
    out = []
    for tag in ("xmin", "ymin", "xmax", "ymax"):
        text = bb.findtext(tag) if bb is not None else None
        try:
            value = float(text)
        except (TypeError, ValueError):
            value = math.nan
        if not math.isfinite(value):
            raise ValueError(f"{url}: object {number}: <bndbox><{tag}> is missing or not a number: {text!r}")
        out.append(value)
    return out[0], out[1], out[2], out[3]


def _boxes(data: bytes, url: str) -> list[Box]:
    """The <object> boxes of an annotation file, in file order; [] for a file without <object>."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{url}: root element <{root.tag}>, not <annotation>")
    boxes: list[Box] = []
    for number, obj in enumerate(root.findall("object"), 1):
        label = obj.findtext("label")
        name = (label if label is not None else obj.findtext("name") or "").strip()
        boxes.append((name, *_corners(obj.find("bndbox"), number, url)))
    return boxes


def _uses(boxes: list[Box]) -> str:
    """The class strings a file's objects carry, with their object counts, for an error."""
    used = [f"{name!r} ({n})" for name, n in Counter(name for name, *_ in boxes).items()]
    return ", ".join(used[:SHOWN]) + (f", ... ({len(used) - SHOWN} more)" if len(used) > SHOWN else "")


def _check_classes(boxes: list[Box], classes: list[str], url: str) -> None:
    unknown = list(dict.fromkeys(name for name, *_ in boxes if name not in classes))
    if unknown:
        raise ValueError(f"{url}: object class(es) {unknown} not in params.classes {classes}. The <label> (else "
                         f"<name>) strings of this file, with their object counts: {_uses(boxes)}. classes "
                         "must list every string the array's files use")


def _clip(boxes: list[Box], shape: tuple[int, int], url: str) -> list[Rect]:
    """Each box as the pixels of the (ny, nx) image it touches: cut to the image, then a fractional corner moved
    outwards (min down, max up). A box with no area in the file, or none left inside the image, raises."""
    ny, nx = shape
    out: list[Rect] = []
    for number, (name, xmin, ymin, xmax, ymax) in enumerate(boxes, 1):
        if not (xmin < xmax and ymin < ymax):
            raise ValueError(f"{url}: object {number} ({name!r}): box x {xmin:g}..{xmax:g} y {ymin:g}..{ymax:g} "
                             "is empty (max is not above min)")
        x0, y0, x1, y1 = max(xmin, 0.0), max(ymin, 0.0), min(xmax, float(nx)), min(ymax, float(ny))
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: object {number} ({name!r}): box x {xmin:g}..{xmax:g} y {ymin:g}..{ymax:g} "
                             f"lies outside the {nx}x{ny} (width x height) image; nothing is left of it after "
                             "the cut to the image")
        out.append((number, math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)))
    return out


def _paint(shape: tuple[int, int], boxes: list[Box], mode: str, classes: list[str], url: str) -> np.ndarray:
    """Boxes filled over pixels [y0, y1) x [x0, x1) of their cut rectangles, largest rectangle first, so the
    smaller of two overlapping boxes is on top (file order breaks ties, the later box on top). instance: 1-based
    object number in the file; semantic: 1-based index of the object's class in `classes`. 0 is background."""
    if len(boxes) > 65535:
        raise ValueError(f"{url}: {len(boxes)} objects exceed uint16 ids")
    _check_classes(boxes, classes, url)
    out = np.zeros(shape, np.uint16)
    for number, x0, y0, x1, y1 in sorted(_clip(boxes, shape, url), key=lambda r: -(r[3] - r[1]) * (r[4] - r[2])):
        out[y0:y1, x0:x1] = number if mode == "instance" else classes.index(boxes[number - 1][0]) + 1
    return out


class _Planes:
    """One file per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx. Annotations: (Y, X), axes zyx."""

    def __init__(self, io: IO, urls: list[str], boxes: str | None, classes: list[str] | None, image_ext: str):
        self._io, self._urls, self._boxes, self._classes, self._ext = io, urls, boxes, classes, image_ext
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded file: its c planes are read in turn
        head = _bytes(io, urls[0])
        self._xml = head.removeprefix(b"\xef\xbb\xbf").lstrip()[:1] == b"<"
        if self._xml:
            first = _boxes(head, urls[0])                   # a file that is not an <annotation> fails at open
            if boxes not in BOX_MODES or not classes:
                raise ValueError(f"{urls[0]} is an XML annotation: set params.boxes ({' or '.join(BOX_MODES)}) "
                                 "and params.classes (every class string the files use, in class id order). "
                                 "The <label> (else <name>) strings of this first file, with their object "
                                 f"counts: {_uses(first) or 'none, it has no <object>'}. Another file may use "
                                 "others; read names them when it meets one that is not listed")
            _check_classes(first, classes, urls[0])
            self._file_shape = self._grid(urls[0])[0]
        else:
            if boxes is not None or classes is not None:
                raise ValueError(f"{urls[0]} is not XML: params.boxes and params.classes apply to annotations only")
            self._file_shape = _jpeg_header(head, urls[0])[0]
        c = self._file_shape[2:]                # () or (3,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape = (len(urls),) + c + self._file_shape[:2]
        self.dtype = np.dtype("uint16" if self._xml else "uint8")
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # JPEG densities describe print size, and the XML has none

    def _image(self, url: str) -> str:
        """The JPEG an annotation file belongs to: the same name with the image extension."""
        stem, dot, _ = url.rpartition(".")
        if not dot or "/" in url[len(stem):]:
            raise ValueError(f"{url}: an annotation file needs an extension to find its image by")
        return f"{stem}.{self._ext}"

    def _grid(self, url: str) -> tuple[tuple[int, int], int | None]:
        """((Y, X), Exif orientation or None) of the JPEG an annotation file belongs to, from its header."""
        image = self._image(url)
        try:
            data = _bytes(self._io, image)
        except KeyError:        # the zip has no such member: say which files of this name it does have
            zip_url, sep, member = image.rpartition("::")
            if not sep:
                raise
            stem = member.rpartition(".")[0] + "."
            same = sorted(n for n in self._io.list(zip_url) if n.startswith(stem))
            raise ValueError(f"{url}: its image {member!r} (the same name with params.image_ext "
                             f"{self._ext!r}) is not in {zip_url}, which holds under this name: "
                             f"{', '.join(same[:SHOWN]) or 'nothing'}") from None
        shape, orientation = _jpeg_header(data, image)
        return (shape[0], shape[1]), orientation

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._file(k)[inner] for k in range(len(self._urls))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._file(range(len(self._urls))[z])[inner].copy()  # IndexError when out of range, like numpy

    def _file(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (3, Y, X), checked against the array's shape."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        data = _bytes(self._io, url)
        if self._xml:
            boxes = _boxes(data, url)
            shape, orientation = self._grid(url)
            if boxes and orientation not in (None, 1):
                raise ValueError(f"{url}: {self._image(url)} has Exif orientation {orientation}, so its stored pixels are "
                                 "turned against the picture the boxes were drawn on; this snippet cannot tell "
                                 "which of the two the box coordinates mean")
            a = _paint(shape, boxes, self._boxes, self._classes, url) if shape == self._file_shape else None
        else:
            shape, _ = _jpeg_header(data, url)              # refused before decoding when it is another shape
            a = np.asarray(imagecodecs.jpeg_decode(data)) if shape == self._file_shape else None
            if a is not None and (a.shape != shape or a.dtype != self.dtype):
                raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says {shape}")
        if a is None:
            raise ValueError(f"{url}: {'the image of this file is ' if self._xml else ''}{shape}, not the first "
                             f"file's {self._file_shape}; all files of one array must agree, choose each "
                             "shape's files with params.numbers / params.skip")
        a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        self._last = (k, a)
        return a


def _stem_key(url: str) -> tuple[str, str]:
    """A file's url without its extension, then the extension: `a-1.jpg`, `a-2.jpg` and `a-1.xml`, `a-2.xml` sort
    alike, so an image glob and an annotation glob over the same stems pair plane for plane."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext) if dot else (url, "")


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by stem; other urls
    pass through, in binding order."""
    out = [u for url in urls for u in sorted(io.expand(url), key=_stem_key)]
    if not out:
        raise ValueError("the urls match no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _numbers(value: object, name: str) -> set[int]:
    """A list of file numbers and inclusive runs (`7`, `"60-61"`) as the set of numbers."""
    out: set[int] = set()
    if not isinstance(value, list) or not value:
        raise ValueError(f"params.{name} must be a list of file numbers and 'a-b' runs, got {value!r}")
    for item in value:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", str(item)) if isinstance(item, (int, str)) else None
        if m is None or isinstance(item, bool) or (m[2] is not None and int(m[2]) < int(m[1])):
            raise ValueError(f"params.{name}: {item!r} is not a file number or an 'a-b' run")
        run = range(int(m[1]), int(m[2] or m[1]) + 1)
        if not out.isdisjoint(run):
            raise ValueError(f"params.{name}: {item!r} repeats a number")
        out.update(run)
    return out


def _runs(numbers: list[int]) -> str:
    """Sorted file numbers as the runs a binding would write: `1-1182`, `1-12, 14, 20-31`."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}-{b}" for a, b in runs[:SHOWN]]
    return ", ".join(shown) + (f", ... ({len(runs) - SHOWN} more runs)" if len(runs) > SHOWN else "")


def _select(urls: list[str], params: dict) -> list[str]:
    """The files `numbers` names, or all but those `skip` names, in the urls' order. A file's number is the last
    run of digits in its name. Every number listed must be a file's, so a missing file is not passed over."""
    numbers, skip, count = params.get("numbers"), params.get("skip"), params.get("count")
    if numbers is not None and skip is not None:
        raise ValueError("params.numbers and params.skip are two ways to choose the files; set one")
    if numbers is not None or skip is not None:
        param = "numbers" if numbers is not None else "skip"
        want = _numbers(numbers if numbers is not None else skip, param)
        by_number: dict[int, str] = {}
        for url in urls:
            digits = re.findall(r"\d+", url.rpartition("::")[2].rpartition("/")[2])
            if not digits:
                raise ValueError(f"{url}: no number in the file name to choose it by")
            if by_number.setdefault(int(digits[-1]), url) != url:
                raise ValueError(f"{url} and {by_number[int(digits[-1])]} have the same file number")
        if missing := sorted(want - set(by_number)):
            raise ValueError(f"params.{param}: no file has the number(s) {_runs(missing)}. The urls stand for "
                             f"{len(by_number)} files, numbered {_runs(list(by_number))}")
        urls = [u for n, u in by_number.items() if (n in want) == (numbers is not None)]
        if not urls:
            raise ValueError("params.skip leaves no file")
    if count is not None and (isinstance(count, bool) or count != len(urls)):
        raise ValueError(f"params.count is {count!r}, but the urls and numbers / skip choose {len(urls)} files")
    return urls


def open_array(src: Source, io: IO) -> Array:
    boxes, classes, ext = src.params.get("boxes"), src.params.get("classes"), src.params.get("image_ext", "jpg")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class strings, got {classes!r}")
    if not (isinstance(ext, str) and re.fullmatch(r"\w+", ext)):
        raise ValueError(f"params.image_ext must be a file extension without the dot, got {ext!r}")
    return _Planes(io, _select(_expand(src.urls, io), src.params), boxes, classes, ext)
