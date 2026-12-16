"""Colour images (JPEG or PNG, whichever a file's first bytes say, whatever its name) kept as loose files of a
Zenodo record, each with a Pascal VOC XML of its name: one image per z plane, and its `<object>` boxes rasterised
on the same plane.

A Zenodo record's files have no directory index (`https://zenodo.org/records/<id>/files/` answers 404), so no
glob url can be expanded and hundreds of plain urls are not a binding. The one url of an array is the record's
API document, `https://zenodo.org/api/records/<id>`, which names every file. `params.images` and
`params.annotations` are `fnmatch` patterns over those names; `params.exclude` leaves files out. An image and
the XML of the same name (without extension) are one plane, the planes ordered by that name; a file without its
partner raises by name until `exclude` names it. Each chosen file is read at
`https://zenodo.org/records/<id>/files/<name>`, whole, and checked against the listing's size and md5.

An array has one shape. The XMLs state their images' `<size>`, and this snippet reads all of them at open, so it
knows every height and width before any pixel. With `params.size` the array is the images of exactly that size
and nothing is added to them. Without it every plane is a canvas, the largest `<size>` height and the largest
`<size>` width among the array's XMLs: a file sits unchanged at the top left of its plane (file pixel (y, x) is
plane pixel (y, x)) and the rest of the plane is 0. Nothing is cropped or resampled.

Without `params.boxes` the array is the images, `zcyx` with c = R, G, B (uint8); with it the array is the boxes,
`zyx` uint16, filled with an object number (`instance`) or a class id (`semantic`). `open_array` reads the
listing and every chosen XML, and no image; `read` fetches and decodes the images it is asked for, and none for
a region that lies on the fill or for a label array.
"""
import hashlib
import json
import re
from collections import Counter
from fnmatch import fnmatchcase
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

# a Zenodo record's API document, or its files listing: <origin>/api/records/<id>[/files]
RECORD = re.compile(r"(https?://[^/?#]+)/api/records/(\d+)(/files)?/?")
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
BOX_MODES = ("instance", "semantic")
SHOWN = 40                  # file names, patterns or sizes listed in an error before it is cut
CLASSES_SHOWN = 500         # ... and class names: the binding has to list every one of them
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
COLOUR = ("this snippet reads 8-bit colour images: a JPEG of three components, or an RGB PNG with or without an "
          "alpha channel")

Listed = tuple[int | None, str | None]      # a file's size in bytes and its checksum, as the listing gives them
# class name; xmin, ymin, xmax, ymax cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, int]


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _stem(name: str) -> str:
    """A file's name without its extension: `1000001.025.jpg` and `1000001.025.xml` give 1000001.025."""
    stem, dot, _ = name.rpartition(".")
    return stem if dot and stem else name


def _quote(name: str) -> str:
    """`name` as one segment of a url path: every byte but letters, digits and `-._~` percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in name.encode("utf-8"))


def _listing(io: IO, url: str) -> tuple[str, dict[str, Listed]]:
    """(the url that a file's quoted name is appended to; {file name: (size, checksum)}) from a record's API
    document (its `files`) or its files listing (its `entries`)."""
    m = RECORD.fullmatch(url)
    if m is None:
        raise ValueError("the url must be the API document of a Zenodo record, https://zenodo.org/api/records/<id> "
                         "(or its files listing, .../api/records/<id>/files): it names every file of the record, "
                         f"and the files are chosen with params.images and params.annotations; got {url!r}")
    try:
        doc = json.loads(io.fetch(url).read_bytes())
        entries = doc["entries" if m[3] else "files"]
        listed = [(e["key"], e.get("size"), e.get("checksum")) for e in entries]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f"{url}: not a Zenodo record's API document (a JSON object whose "
                         f"`{'entries' if m[3] else 'files'}` hold one `{{key: <file name>, size, checksum}}` per "
                         "file; a record whose files are restricted lists none)") from None
    files: dict[str, Listed] = {}
    for key, size, checksum in listed:
        if not isinstance(key, str) or not key or key in (".", "..") or any(ord(ch) < 32 for ch in key):
            raise ValueError(f"{url}: the file name {str(key)[:200]!r} is not one this snippet reads")
        if key in files:
            raise ValueError(f"{url}: names the file {key!r} twice")
        files[key] = (size if isinstance(size, int) and not isinstance(size, bool) else None,
                      checksum if isinstance(checksum, str) else None)
    if not files:
        raise ValueError(f"{url}: the record lists no files (they may be restricted)")
    return f"{m[1]}/records/{m[2]}/files/", files


def _file(io: IO, url: str, listed: Listed) -> bytes:
    """The whole file, which must have the size and the md5 the listing gives for it."""
    data = io.fetch(url).read_bytes()
    size, checksum = listed
    if size is not None and len(data) != size:
        raise ValueError(f"{url}: {len(data)} bytes, the record's listing says {size}")
    if checksum is not None and checksum.startswith("md5:"):
        if hashlib.md5(data, usedforsecurity=False).hexdigest() != checksum[4:].lower():
            raise ValueError(f"{url}: the file's md5 is not the {checksum[4:]} of the record's listing")
    return data


def _offers(names: list[str]) -> str:
    """What the record holds, as patterns a binding can use: one per extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        count["*." + name.rpartition(".")[2] if "." in name[1:] else name] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _size_offers(sizes: list[tuple[int, int]]) -> str:
    """What the XMLs offer `params.size`: each <size> as [height, width] with its file count, the most frequent
    first."""
    count = Counter(sizes)
    return _cut([f"[{ny}, {nx}] ({n})" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))])


def _pick(names: list[str], pattern: object, param: str, what: str, url: str) -> dict[str, str]:
    """The files `pattern` matches, by stem. A missing pattern, one that matches nothing and one that matches two
    files of one stem raise, naming what the record holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the record's file names for {what}. "
                         f"{url} lists {len(names)} files (without those of params.exclude): {_offers(names)}")
    by_stem: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _stem(name) in by_stem:
            raise ValueError(f"params.{param} {pattern!r} matches two files named {_stem(name)!r} "
                             f"({by_stem[_stem(name)]}, {name}); a plane is told by its file name without the "
                             f"extension, so the pattern takes one extension. {url} lists: {_offers(names)}")
        by_stem[_stem(name)] = name
    if not by_stem:
        raise ValueError(f"params.{param} {pattern!r} matches none of the {len(names)} files {url} lists (without "
                         f"those of params.exclude): {_offers(names)}")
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
    to the image: its part beyond an edge is no pixel of the file. One that keeps no pixel raises."""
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
    if len(boxes) > 65535:
        raise ValueError(f"{name}: {len(boxes)} objects exceed uint16 ids")
    return (ny, nx), boxes


def _orientation(data: bytes) -> int | None:
    """The Exif Orientation tag (0x0112) of a JPEG, from the segments before its first scan, or None."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                      # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        if marker == 0xDA:                                      # start of scan
            break
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00":
            exif = data[pos + 10:pos + 2 + length]
            order = {b"II": "little", b"MM": "big"}.get(exif[:2])
            if order is None or len(exif) < 8:
                return None
            ifd = int.from_bytes(exif[4:8], order)
            for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
                entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
                if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
                    return int.from_bytes(entry[8:10], order)
            return None
        pos += 2 + length
    return None


def _decode(data: bytes, name: str) -> np.ndarray:
    """The samples of a colour JPEG or PNG as (Y, X, 3) uint8, as stored. A PNG's alpha channel is left out when
    it is 255 everywhere; any other alpha raises, since the picture would then not be its colour samples alone.
    A JPEG whose Exif orientation turns the picture raises: its boxes may be drawn on the turned picture."""
    if data[:8] == PNG:
        kind, img = "PNG", np.asarray(imagecodecs.png_decode(data))
    elif data[:3] == JPEG:
        if (orientation := _orientation(data)) not in (None, 0, 1):
            raise ValueError(f"{name}: a JPEG with Exif orientation {orientation}: its stored pixels are turned "
                             "against the picture a viewer shows, and the XML does not say which of the two its "
                             "boxes are drawn on; this snippet reads images that are stored as shown")
        kind, img = "JPEG", np.asarray(imagecodecs.jpeg_decode(data))
    else:
        raise ValueError(f"{name}: neither a JPEG nor a PNG file (starts {data[:8]!r}); name it in params.exclude "
                         "or choose the images with another pattern")
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] not in ((3, 4) if kind == "PNG" else (3,)):
        raise ValueError(f"{name}: a {kind} that decodes as {img.dtype} {img.shape}; {COLOUR}")
    if img.shape[2] == 4:
        if img[..., 3].min() != 255:
            raise ValueError(f"{name}: a PNG whose alpha channel is not 255 everywhere "
                             f"({np.count_nonzero(img[..., 3] != 255)} of {img.shape[0] * img.shape[1]} pixels are "
                             "not opaque); this snippet reads opaque images only")
        img = img[..., :3]
    return img


class _Stack:
    """One file per z plane, each plane a canvas of zeros with the file at its top left."""
    access = "plane"            # a y/x region that meets the image costs its whole file
    voxel_size_nm = None        # JPEG and PNG densities are print sizes, and VOC XML has none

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
            return np.array(self._plane(range(self.shape[0])[z], idx))     # IndexError when out of range, like numpy
        planes = [self._plane(k, idx) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)     # a copy, as the single plane above: the plane kept is never handed out


class _Images(_Stack):
    """The images: (3, Y, X) per plane, c = R, G, B."""

    def __init__(self, io: IO, urls: list[str], listed: list[Listed], sizes: list[tuple[int, int]],
                 canvas: tuple[int, int]):
        super().__init__(sizes)
        self._io, self._urls, self._listed = io, urls, listed
        self.axes = "zcyx"
        self.shape = (len(urls), 3, *canvas)
        self.dtype = np.dtype("uint8")

    def _build(self, k: int) -> np.ndarray:
        url = self._urls[k]
        img = _decode(_file(self._io, url, self._listed[k]), url)
        ny, nx = self._sizes[k]
        if img.shape[:2] != (ny, nx):
            raise ValueError(f"{url}: the image is {img.shape[0]}x{img.shape[1]} (height x width) but the <size> of "
                             f"its XML says {ny}x{nx}; the array and the boxes are laid out by <size>, so the two "
                             "must agree. Name the image and its XML in params.exclude to leave the pair out")
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[:, :ny, :nx] = np.moveaxis(img, 2, 0)
        return plane


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], sizes: list[tuple[int, int]], canvas: tuple[int, int], mode: str,
                 classes: list[str]):
        super().__init__(sizes)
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


def _patterns(value: object) -> list[str]:
    if value is None:
        return []
    if not (isinstance(value, list) and all(isinstance(p, str) and p for p in value)):
        raise ValueError("params.exclude must be a list of file names or fnmatch patterns over the record's file "
                         f"names, the files to leave out, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, size = params.get("boxes"), params.get("classes"), params.get("size")
    if len(src.urls) != 1:
        raise ValueError("the binding gives one url, the API document of the Zenodo record that holds the images "
                         "and their XMLs (https://zenodo.org/api/records/<id>); the file patterns go in "
                         f"params.images and params.annotations, got {list(src.urls)}")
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
    exclude = _patterns(params.get("exclude"))
    url = src.urls[0]
    base, files = _listing(io, url)
    for pattern in exclude:
        if not any(fnmatchcase(name, pattern) for name in files):
            raise ValueError(f"params.exclude {pattern!r} matches none of the {len(files)} files {url} lists: "
                             f"{_offers(list(files))}")
    names = [name for name in files if not any(fnmatchcase(name, pattern) for pattern in exclude)]
    images = _pick(names, params.get("images"), "images", "the images, e.g. '*.jpg'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the Pascal VOC XMLs, one per image and named like it, e.g. '*.xml'", url)
    if both := sorted(set(images.values()) & set(xmls.values())):
        raise ValueError(f"params.images and params.annotations both match {len(both)} file(s): {_cut(both)}")
    lone = sorted(images[s] for s in set(images) - set(xmls)), sorted(xmls[s] for s in set(xmls) - set(images))
    if lone[0] or lone[1]:
        raise ValueError(f"{url}: params.images and params.annotations do not match the same file names: "
                         f"{len(lone[0])} of {len(images)} images have no XML ({_cut(lone[0]) or 'none'}) and "
                         f"{len(lone[1])} of {len(xmls)} XMLs have no image ({_cut(lone[1]) or 'none'}). A plane is "
                         "an image and the XML of its name, so both patterns must match the same names (without "
                         "extension): name the files to leave out in params.exclude, the same list for a raw and "
                         f"its labels. The record lists: {_offers(list(files))}")
    stems = sorted(images)
    parsed: dict[str, tuple[tuple[int, int], list[Box]]] = {}
    for stem in stems:
        xml = base + _quote(xmls[stem])
        parsed[stem] = _voc(_file(io, xml, files[xmls[stem]]), xml)
    if size is not None:
        stems = [stem for stem in stems if parsed[stem][0] == tuple(size)]
        if not stems:
            raise ValueError(f"params.size {size} is the <size> of no XML matched by {params.get('annotations')!r}"
                             f". Their <size>s, as [height, width] with the number of files: "
                             f"{_size_offers([p[0] for p in parsed.values()])}")
    sizes = [parsed[stem][0] for stem in stems]
    canvas = (max(ny for ny, _ in sizes), max(nx for _, nx in sizes))
    if mode is None:
        return _Images(io, [base + _quote(images[stem]) for stem in stems], [files[images[stem]] for stem in stems],
                       sizes, canvas)
    boxes = [parsed[stem][1] for stem in stems]
    used = Counter(label for file in boxes for label, *_ in file)
    offer = (f"The {len(stems)} XMLs of the array use, with their object counts: "
             + (_cut([f"{label!r} ({n})" for label, n in sorted(used.items())], CLASSES_SHOWN) or "no object"))
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with params.boxes: every object <name> the XMLs use, as a "
                         f"list of distinct names in class id order, got {classes!r}. {offer}")
    unknown = [label for label in sorted(used) if label not in classes]
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {_cut([repr(u) for u in unknown], CLASSES_SHOWN)}, "
                         f"which the XMLs use. {offer}")
    return _Boxes(boxes, sizes, canvas, mode, classes)
