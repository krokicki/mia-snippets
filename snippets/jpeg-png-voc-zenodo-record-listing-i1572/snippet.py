"""Loose JPEG and PNG images of a Zenodo record, or the Pascal VOC XML boxes that belong to them, chosen by a
glob over the record's own file listing and stacked along z, one image per plane.

The one url is the listing: the JSON document Zenodo's API gives for a record
(`https://zenodo.org/api/records/<id>`), whose `files[]` name every file of the deposit (`key`) and where its
bytes are (`links.self`). Zenodo serves no directory index (`https://zenodo.org/records/<id>/files/` answers
404), so no glob url can stand for the files of a record; the listing is fetched once, whole (the host ignores
Range on it), and `params.files` chooses the images from its names. The planes are the matches sorted by stem
(the name without its extension).

An image is decoded by what its first bytes say it is, never by its name: a file named `.jpg` that holds PNG
data is read as the PNG it is. An RGB file is three `c` planes (zcyx), a grey file none (zyx); the alpha sample
of a PNG is dropped where it is opaque everywhere and refused otherwise. With `params.boxes` and
`params.classes` the array is the label array of the same images instead: the annotation of `<stem>.<ext>` is
the listing's `<stem>.xml`, a Pascal VOC `<annotation>` as labelImg writes it, and every `<object>` box of it is
filled on the grid its `<size>` states, by its 1-based object number (`boxes: instance`) or by the 1-based
position of its `<name>` in `classes` (`boxes: semantic`). Raw and labels take the same url, `files` and `count`,
so their planes agree.

An array has one shape, and the images of a deposit may have several, mixed under one naming scheme. With
`params.size` [height, width] the array is the chosen images whose XML states that `<size>`: `open_array` then
reads the XML of every chosen image, so it knows the sizes and the class names itself and its errors list them.
Without it the array is all the chosen images, which must then be of one size: `open_array` reads the listing
and the first file only (an image's header, or the first XML), and `read` raises on a file whose size or class
names are not the array's. `params.without_xml` pins how many chosen images have no XML; they are left out.

`read` fetches the image of each plane it is asked for, whole.
"""
import json
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8"
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
PNG_SAMPLES = {0: (1, False), 2: (3, False), 4: (1, True), 6: (3, True)}    # colour type: samples kept, alpha
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}     # the JPEG markers that open a frame header
ORIENTATION = 0x0112        # the Exif tag that says how a viewer turns the picture
GROUPS = 40         # name shapes an error lists
NAMED = 5           # file names an error shows of a group
CLASSES_SHOWN = 300     # class names an error lists: the binding copies them from it

# class name; xmin, ymin, xmax, ymax cut to the image; the area of the box as the XML gives it
Box = tuple[str, int, int, int, int, int]
# (height, width), samples (1 grey, 3 RGB), dtype name, what the file is ("JPEG", "8-bit RGB with alpha PNG")
Header = tuple[tuple[int, int], int, str, str]


def _few(names: list[str], shown: int = NAMED) -> str:
    return ", ".join(repr(n) for n in names[:shown]) + (f", ... ({len(names) - shown} more)"
                                                        if len(names) > shown else "")


def _stem(key: str) -> str:
    """A file's name without its extension: `2_601.jpg` and `2_601.xml` give 2_601, `1000001.025.jpg` gives
    1000001.025."""
    folder, slash, base = key.rpartition("/")
    stem, dot, _ = base.rpartition(".")
    return folder + slash + (stem if dot and stem else base)


def _listing(io: IO, url: str) -> dict[str, str]:
    """The files a Zenodo record JSON names: {key: the url of its bytes}, in the listing's order."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of a Zenodo record's JSON "
                         "(https://zenodo.org/api/records/<id>), not a glob, a zip member or a folder; the files "
                         "are chosen by params.files")
    data = io.fetch(url).read_bytes()
    what = ("This snippet reads the JSON document of a Zenodo record, https://zenodo.org/api/records/<id>, whose "
            "`files` is a list of {key, links: {self}} objects, one per file of the deposit (not the record's "
            "page https://zenodo.org/records/<id>, and not a file of it)")
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({str(e)[:80]}; it starts {data[:40]!r}). {what}") from None
    files = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(files, list) or not files:
        raise ValueError(f"{url}: no `files` list with at least one entry (got {str(files)[:120]!r}; a restricted "
                         f"or embargoed record lists none). {what}")
    found: dict[str, str] = {}
    for n, entry in enumerate(files):
        key = entry.get("key") if isinstance(entry, dict) else None
        links = entry.get("links") if isinstance(entry, dict) else None
        link = links.get("self") if isinstance(links, dict) else None
        if not isinstance(key, str) or not key or not isinstance(link, str) \
                or not link.startswith(("https://", "http://")) or "::" in link:
            raise ValueError(f"{url}: entry {n} of `files` has no usable `key` and `links.self` (the file's name "
                             f"and the url of its bytes): {str(entry)[:200]!r}. {what}")
        if key in found:
            raise ValueError(f"{url} names {key!r} twice, and a file is one plane")
        found[key] = link
    return found


def _offers(keys: list[str]) -> str:
    """What the listing names, as groups of names of one shape (each run of digits written `#`), with the number
    of files and the first and last name of each."""
    groups: dict[str, list[str]] = {}
    for key in sorted(keys):
        groups.setdefault(re.sub(r"\d+", "#", key), []).append(key)
    said = [f"{shape!r} ({len(names)}: " + (f"{names[0]!r} to {names[-1]!r}" if len(names) > 1 else repr(names[0]))
            + ")" for shape, names in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))[:GROUPS]]
    return ("; ".join(said) + (f"; and {len(groups) - GROUPS} more shapes" if len(groups) > GROUPS else "")
            + " (name shapes, # standing for a run of digits; not patterns)")


def _chosen(listing: dict[str, str], pattern: object, url: str) -> list[str]:
    """The keys params.files matches, sorted by stem. A missing pattern, one that matches nothing and one that
    matches two files of one stem raise, saying what the listing names."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.files is needed: an fnmatch pattern (case-sensitive) over the file names of "
                         f"{url} that chooses the images of one size, e.g. '2_*.jpg'. The listing names "
                         f"{len(listing)} files: {_offers(list(listing))}")
    chosen = sorted((k for k in listing if fnmatchcase(k, pattern)), key=lambda k: (_stem(k), k))
    if not chosen:
        raise ValueError(f"params.files {pattern!r} matches no file name of {url} (fnmatch, case-sensitive), which "
                         f"names {len(listing)} files: {_offers(list(listing))}")
    for a, b in zip(chosen, chosen[1:]):
        if _stem(a) == _stem(b):
            raise ValueError(f"params.files {pattern!r} matches two files of one stem, {a!r} and {b!r}: the pattern "
                             "chooses the images only (a plane is an image, and its annotation is found by its "
                             f"stem), e.g. '*.jpg' and not '*'. The listing names: {_offers(list(listing))}")
    return chosen


def _orientation(tiff: bytes) -> int | None:
    """The Orientation of an Exif block (a TIFF header and its first directory), or None when it has none."""
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return None
    try:
        (at,) = struct.unpack_from(order + "I", tiff, 4)
        (entries,) = struct.unpack_from(order + "H", tiff, at)
        for i in range(entries):
            tag, _, _, value = struct.unpack_from(order + "HHIH", tiff, at + 2 + 12 * i)
            if tag == ORIENTATION:
                return value
    except struct.error:
        return None
    return None


def _jpeg_header(data: bytes, name: str) -> Header:
    """What a JPEG's frame header says, found by walking its segments; nothing is decoded."""
    at, turned = 2, None
    while at + 4 <= len(data) and data[at] == 0xFF:
        marker = data[at + 1]
        if marker == 0xFF:              # a fill byte before a marker
            at += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:    # markers without a segment
            at += 2
            continue
        if marker in (0xD9, 0xDA):      # the image ends, or its scan starts, before any frame header
            break
        length = int.from_bytes(data[at + 2:at + 4], "big")
        segment = data[at + 4:at + 2 + length]
        if marker == 0xE1 and segment[:6] == b"Exif\0\0":
            turned = _orientation(segment[6:])
        if marker in SOF and len(segment) >= 6:
            bits, ny, nx, samples = struct.unpack(">BHHB", segment[:6])
            if bits != 8 or samples not in (1, 3) or ny < 1 or nx < 1:
                raise ValueError(f"{name}: a JPEG of {samples} component(s) with {bits} bits each, {ny}x{nx} "
                                 "(height x width); this snippet reads 8-bit grey and three-component JPEGs")
            if turned is not None and 2 <= turned <= 8:
                raise ValueError(f"{name}: a JPEG with Exif orientation {turned}: a viewer shows it turned, and "
                                 "an annotation tool draws its boxes on the turned picture. This snippet returns "
                                 "the stored pixels and turns nothing, so it does not read this file")
            return (ny, nx), samples, "uint8", "JPEG"
        at += 2 + length
    raise ValueError(f"{name}: starts like a JPEG but has no frame header in its {len(data)} bytes (a cut file?)")


def _header(data: bytes, name: str) -> Header:
    """What an image file says it is, by its first bytes: a PNG's IHDR or a JPEG's frame header. Anything else
    raises, saying what the bytes are."""
    if data[:8] == PNG_MAGIC:
        if len(data) < 29 or data[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without an IHDR chunk at its start")
        nx, ny, bits, colour = struct.unpack(">IIBB", data[16:26])
        kind = f"{bits}-bit {PNG_COLOURS.get(colour, f'colour type {colour}')} PNG"
        if colour not in PNG_SAMPLES or bits not in (8, 16) or ny < 1 or nx < 1:
            raise ValueError(f"{name}: {kind} data, {ny}x{nx} (height x width); this snippet reads 8- and 16-bit grey "
                             "and RGB PNGs, with or without an opaque alpha sample (no palette, no 1-, 2- or "
                             "4-bit samples)")
        return (ny, nx), PNG_SAMPLES[colour][0], "uint8" if bits == 8 else "uint16", kind
    if data[:2] == JPEG_MAGIC:
        return _jpeg_header(data, name)
    hint = (" It is XML: params.files must choose the images, their annotations are found by name"
            if data.lstrip()[:1] == b"<" else "")
    raise ValueError(f"{name}: neither a PNG nor a JPEG by its first bytes ({data[:8]!r}), whatever its name says; "
                     f"this snippet decodes those two.{hint}")


def _decode(data: bytes, name: str, header: Header) -> np.ndarray:
    """The pixels of an image file: (Y, X) for a grey file, (3, Y, X) for an RGB one (c = R, G, B), values as
    stored. A PNG's alpha sample is dropped where every pixel is opaque; anything else raises."""
    (ny, nx), samples, dtype, kind = header
    png = data[:8] == PNG_MAGIC
    img = np.asarray(imagecodecs.png_decode(data) if png else imagecodecs.jpeg_decode(data))
    alpha = png and PNG_SAMPLES[data[25]][1]
    stored = samples + (1 if alpha else 0)
    if img.dtype != np.dtype(dtype) or img.shape != ((ny, nx) if stored == 1 else (ny, nx, stored)):
        # e.g. a PNG's tRNS chunk, which the decoder turns into an alpha sample its IHDR does not announce
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {dtype} {ny}x{nx} (height x width) "
                         f"with {stored} sample(s) that its header announces ({kind}; a transparency chunk?)")
    if alpha:
        if int(img[..., -1].min()) != np.iinfo(img.dtype).max:
            raise ValueError(f"{name}: {kind} data whose alpha sample is not opaque everywhere (its least value is "
                             f"{int(img[..., -1].min())}); what such a picture shows depends on what it is laid "
                             "over, so this snippet does not read it")
        img = img[..., :-1] if samples == 3 else img[..., 0]
    return np.ascontiguousarray(np.moveaxis(img, 2, 0)) if samples == 3 else np.ascontiguousarray(img)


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
    <path> and <folder> are not read: they name the file the annotator had, not the deposit's."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e}; it starts {data[:16]!r})") from None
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
        raise ValueError(f"{name}: {len(boxes)} objects in one file exceed uint16 ids")
    return (ny, nx), boxes


def _texts(io: IO, urls: list[str]) -> list[bytes]:
    """The whole of several small files, in the order asked: at once where the harness reads several
    (`io.read_many`, on the job's connections), else one fetch after the other."""
    many = getattr(io, "read_many", None)
    if many is not None and len(urls) > 1:
        try:
            bodies = many(list(urls))
        except NeedsFetch:      # a host that gives no length or ignores Range: whole files, one at a time
            bodies = None
        if bodies is not None:
            gone = [u for u, body in zip(urls, bodies) if body is None]
            if gone:
                raise FileNotFoundError(f"{len(gone)} file(s) that the listing names are not there (404): "
                                        f"{_few(gone)}")
            return bodies
    return [io.fetch(u).read_bytes() for u in urls]


def _sized(size: object, grids: list[tuple[int, int]], names: list[str], pattern: str) -> list[int]:
    """The planes params.size takes, as indices into the paired images: those whose XML states that <size>.
    Anything that is not the <size> of an XML raises with every size and its file count."""
    count = Counter(grids)
    offer = "; ".join(f"[{ny}, {nx}] ({n} file(s), the first {names[grids.index((ny, nx))]})"
                      for (ny, nx), n in sorted(count.items(), key=lambda item: (-item[1], item[0])))
    told = (f"The <size> (as [height, width]) of the XMLs of the images that params.files {pattern!r} chooses: "
            f"{offer}. One array per size: give each its `size`, on the raw and on its labels")
    if not (isinstance(size, (list, tuple)) and len(size) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in size)):
        raise ValueError(f"params.size must be [height, width], two whole numbers of pixels, got {size!r}. {told}")
    chosen = [k for k, grid in enumerate(grids) if grid == tuple(size)]
    if not chosen:
        raise ValueError(f"params.size {list(size)} is the <size> of no XML. {told}")
    return chosen


def _names(boxes: list[Box]) -> list[str]:
    return sorted({label for label, *_ in boxes})


class _Stack:
    """One file per z plane, fetched whole when a region of its plane is read."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # a PNG's pHYs and a JPEG's density are print sizes, and VOC XML has none

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, io: IO, names: list[str], urls: list[str]) -> None:
        self._io, self._names, self._urls = io, names, urls
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _bytes(self, k: int) -> bytes:
        return self._io.fetch(self._urls[k]).read_bytes()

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
    """The images: (Y, X) per plane for grey files, (3, Y, X) for RGB ones. JPEGs and PNGs may be mixed; every
    file must have the first file's height, width, samples and sample type. `stated` is the <size> the XMLs of
    these images state (params.size), which the images must then have."""

    def __init__(self, io: IO, names: list[str], urls: list[str], pattern: str,
                 stated: tuple[int, int] | None) -> None:
        super().__init__(io, names, urls)
        self._pattern, self._stated = pattern, stated
        header = _header(self._bytes(0), names[0])
        self._grid, self._samples, dtype, _ = header
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(names), *((3,) if self._samples == 3 else ()), *self._grid)
        self.dtype = np.dtype(dtype)
        self._same(0, header)

    def _same(self, k: int, header: Header) -> None:
        grid, samples, dtype, kind = header
        if self._stated is not None and grid != self._stated:
            raise ValueError(f"{self._names[k]} (plane {k}): {kind} data of {grid[0]}x{grid[1]} (height x width), "
                             f"but the <size> of its XML says {self._stated[0]}x{self._stated[1]}; the planes are "
                             "chosen and the boxes placed by <size>, so the two must agree")
        if (grid, samples, np.dtype(dtype)) != (self._grid, self._samples, self.dtype):
            raise ValueError(f"{self._names[k]} (plane {k}): {kind} data of {grid[0]}x{grid[1]} (height x width) with "
                             f"{samples} sample(s) of {dtype}, but the array's first file, {self._names[0]}, is "
                             f"{self._grid[0]}x{self._grid[1]} with {self._samples} of {self.dtype}. An array has "
                             "one shape. Where the images have XMLs, set params.size to the [height, width] of "
                             "this array, on it and on its labels: open then reads the XML of every chosen image "
                             "and takes those of that <size> (a size no XML states is answered with every size "
                             f"and its file count). Otherwise narrow params.files ({self._pattern!r}) to the "
                             "images of one size")

    def _build(self, k: int) -> np.ndarray:
        data = self._bytes(k)
        header = _header(data, self._names[k])
        self._same(k, header)
        return _decode(data, self._names[k], header)


class _Boxes(_Stack):
    """The boxes of each image's XML painted on its plane: uint16, 0 where no box is. `parsed` holds the XMLs
    that open read (params.size); without it the XML of a plane is fetched when the plane is read."""

    def __init__(self, io: IO, names: list[str], urls: list[str], pattern: str, mode: str, classes: object,
                 parsed: list[tuple[tuple[int, int], list[Box]]] | None, every: Counter | None) -> None:
        super().__init__(io, names, urls)
        self._pattern, self._mode, self._parsed = pattern, mode, parsed
        self._grid, first = parsed[0] if parsed is not None else _voc(self._bytes(0), names[0])
        if every is not None:
            self._offer = ("The XMLs of the images that params.files chooses (of every size) use, with their "
                           "object counts: " + _few([f"{label} ({n})" for label, n in sorted(every.items())],
                                                    CLASSES_SHOWN) + ". One list gives the arrays of all sizes "
                           "the same ids")
        else:
            self._offer = (f"The first XML, {names[0]}, uses {_names(first)}; without params.size the others are "
                           "read plane by plane, and one that uses a name that is not listed raises and names it")
        if not (isinstance(classes, list) and 0 < len(classes) <= 65535 and len(set(map(str, classes))) == len(classes)
                and all(isinstance(c, str) and c for c in classes)):
            raise ValueError("params.classes is needed with params.boxes: every object <name> the XMLs use, as a "
                             f"list of distinct names in class id order, got {classes!r}. {self._offer}")
        self._classes: list[str] = classes
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        for k, (_, boxes) in enumerate(parsed if parsed is not None else [(self._grid, first)]):
            self._known(k, boxes)
        self.axes = "zyx"
        self.shape = (len(names), *self._grid)
        self.dtype = np.dtype("uint16")

    def _known(self, k: int, boxes: list[Box]) -> None:
        unknown = [label for label in _names(boxes) if label not in self._ids]
        if unknown:
            raise ValueError(f"{self._names[k]} (plane {k}) uses the object <name>(s) {unknown}, which "
                             f"params.classes {self._classes} lacks. {self._offer}. Add every name the XMLs use "
                             "to classes, after the ones it has (the ids of those then stay)")

    def _build(self, k: int) -> np.ndarray:
        """Boxes filled over pixels [ymin, ymax) x [xmin, xmax), largest first (by the area the XML gives, before
        the cut to the image), so the smaller of two overlapping boxes is on top; file order breaks ties, the
        later box on top. instance: 1-based object number in the file; semantic: 1-based index of the object's
        name in `classes`."""
        if self._parsed is not None:
            grid, boxes = self._parsed[k]
        else:
            grid, boxes = _voc(self._bytes(k), self._names[k])
            if grid != self._grid:
                raise ValueError(f"{self._names[k]} (plane {k}): its <size> is {grid[0]}x{grid[1]} (height x width), "
                                 f"but that of the array's first XML, {self._names[0]}, is {self._grid[0]}x"
                                 f"{self._grid[1]}. An array has one shape: set params.size to the [height, width] "
                                 "of this array, on it and on its raw (open then reads the XML of every chosen "
                                 "image and takes those of that <size>; a size no XML states is answered with "
                                 "every size and its file count)")
            self._known(k, boxes)
        plane = np.zeros(self._grid, self.dtype)
        for i in sorted(range(len(boxes)), key=lambda i: -boxes[i][5]):
            label, x0, y0, x1, y1, _ = boxes[i]
            plane[y0:y1, x0:x1] = i + 1 if self._mode == "instance" else self._ids[label]
        return plane


def _counted(count: object, planes: list[str], how: str) -> None:
    if count is not None and count != len(planes):
        raise ValueError(f"params.count is {count}, but {how} gives {len(planes)} planes (first {planes[0]!r}, last "
                         f"{planes[-1]!r}); the record has changed, or the count is another array's")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, size = params.get("boxes"), params.get("classes"), params.get("size")
    if len(src.urls) != 1:
        raise ValueError("the binding gives one url, the JSON of the Zenodo record that lists the files "
                         f"(https://zenodo.org/api/records/<id>), got {len(src.urls)}; the images are chosen by "
                         "params.files, and a label array (params.boxes) takes the same url")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes of the images' "
                         f"XMLs; leave it out for the images), got {mode!r}")
    if mode is None and classes is not None:
        raise ValueError(f"params.classes is given without params.boxes: set boxes to one of {BOX_MODES} for the "
                         "array of boxes, or drop classes for the array of images")
    for name, least in (("count", 1), ("without_xml", 0)):
        value = params.get(name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < least):
            raise ValueError(f"params.{name} must be a whole number, {least} or more, got {value!r}")
    count, without = params.get("count"), params.get("without_xml")
    url = src.urls[0]
    listing = _listing(io, url)
    pattern = params.get("files")
    chosen = _chosen(listing, pattern, url)
    how = f"params.files {pattern!r}"
    if mode is None and size is None and without is None:       # the images as they are named: no XML is read
        _counted(count, chosen, how)
        return _Images(io, chosen, [listing[key] for key in chosen], pattern, None)
    same = [key for key in chosen if key == f"{_stem(key)}.xml"]
    if same:
        raise ValueError(f"params.files {pattern!r} matches XML files ({_few(same)}): it chooses the images, as "
                         "on the raw array, and the annotation of <stem>.<ext> is found as <stem>.xml")
    lone = [key for key in chosen if f"{_stem(key)}.xml" not in listing]
    if len(lone) != (without or 0):
        raise ValueError(f"{len(lone)} of the {len(chosen)} images that params.files {pattern!r} chooses have no "
                         f"<stem>.xml in {url}" + (f" ({_few(lone)})" if lone else "") + ", and "
                         f"params.without_xml is {without or 0}. A plane is an image and the XML of its name, so "
                         f"an image without one is left out of the array: set without_xml to {len(lone)}, on the "
                         "raw and on its labels, where the deposit holds images that were not annotated. The "
                         f"listing names: {_offers(list(listing))}")
    images = [key for key in chosen if f"{_stem(key)}.xml" in listing]
    if not images:
        raise ValueError(f"none of the {len(chosen)} images that params.files {pattern!r} chooses has a <stem>.xml "
                         f"in {url}, which names: {_offers(list(listing))}")
    xmls = [f"{_stem(key)}.xml" for key in images]
    how += f" less the {len(lone)} images without XML" if lone else ""
    if size is None:        # one size, taken from the first file; the others are checked as they are read
        _counted(count, images, how)
        if mode is None:
            return _Images(io, images, [listing[key] for key in images], pattern, None)
        return _Boxes(io, xmls, [listing[xml] for xml in xmls], pattern, mode, classes, None, None)
    parsed = [_voc(data, xml) for data, xml in zip(_texts(io, [listing[xml] for xml in xmls]), xmls)]
    which = _sized(size, [grid for grid, _ in parsed], images, pattern)
    images, xmls = [images[k] for k in which], [xmls[k] for k in which]
    _counted(count, images, f"{how} with params.size {list(size)}")
    if mode is None:
        return _Images(io, images, [listing[key] for key in images], pattern, (size[0], size[1]))
    every = Counter(label for _, boxes in parsed for label, *_ in boxes)
    return _Boxes(io, xmls, [listing[xml] for xml in xmls], pattern, mode, classes, [parsed[k] for k in which], every)
