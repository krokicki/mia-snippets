"""JPEG images and a Pascal VOC XML per image as plain HTTP files in folders that have no directory index, the
file set taken from the deposit's own id lists (a VOC `ImageSets/Main/*.txt`: one id per line): one image per z
plane, or (with `params.boxes`) the boxes of its XML painted on the same plane.

The urls are the id lists. The planes are the ids of all lists, sorted as text; an id that occurs twice raises.
`params.images` and `params.annotations` say where an id's files are, as a url with `{id}` where the id goes.

- The array of images (`images`): open reads the lists and the first JPEG's header; a plane is its JPEG, fetched
  whole and decoded whole.
- The array of boxes (`annotations`, `boxes`, `classes`): open reads the lists and every XML, so everything the
  XMLs say is settled there: the one `<size>` they state (the grid), every `<name>` (held against `classes`) and
  every box. A box whose xmin equals its xmax or whose ymin equals its ymax covers no pixel: it is left out, the
  other objects keeping their object numbers, and `params.empty_boxes` is how many such boxes the XMLs hold. Open
  raises on another number and lists every one. A plane then costs no further bytes.
"""
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
LABEL_ONLY = ("annotations", "classes", "empty_boxes")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]*")     # an id becomes part of a url's path: no '/', '%', '?' or space
SHOWN = 40              # ids, sizes or classes listed in an error before it is cut
EMPTY_SHOWN = 100       # ... and boxes without area: all of them, short of a set that is mostly such boxes
ID_MAX = 65535          # the boxes are uint16
GONE = (404, 410)       # the answers of a host that has no file at a url
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

Size = tuple[int, int]                              # height, width
Box = tuple[int, str, int, int, int, int]           # object number in its file (from 1), name, xmin, ymin, xmax, ymax
Voc = tuple[Size, list[Box], list[Box]]             # <size>, the boxes with area, the boxes without
Header = tuple[int, int, int, int | None]           # height, width, samples, Exif orientation


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _fetch(io: IO, url: str, hint: str) -> Path:
    """The whole file at `url`. A url the host has no file at raises with `hint`, which says where the url came
    from; every other failure is `io`'s own."""
    try:
        return io.fetch(url)
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status in GONE:
            raise FileNotFoundError(f"{url} is not there (HTTP {status}): {hint}") from None
        raise


def _ids(urls: list[str], io: IO) -> tuple[list[str], str]:
    """(the ids of all the lists, sorted as text; what the lists hold, for an error). A list is text with one id
    per line; blank lines are skipped, the space around an id is not part of it, and an id in two lines raises."""
    seen: dict[str, str] = {}       # id -> where it was read
    held: list[str] = []
    for url in urls:
        if "::" in url:
            raise ValueError(f"{url}: the urls are id lists as plain files (one id per line, e.g. a VOC "
                             "ImageSets/Main/trainval.txt), not zip members or globs; where an id's files are goes "
                             "in params.images and params.annotations")
        data = _fetch(io, url, "the urls are the deposit's id lists, text files with one id per line").read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{url} is not a text file (it starts {data[:8]!r}). The urls are id lists, one id "
                             "per line (e.g. a VOC ImageSets/Main/trainval.txt); the images and XMLs are named by "
                             "params.images and params.annotations, with {id} where an id goes") from None
        before = len(seen)
        for number, line in enumerate(text.splitlines(), 1):
            one = line.strip()
            if not one:
                continue
            where = f"{url} line {number}"
            if not ID.fullmatch(one):
                raise ValueError(f"{where} is {one[:80]!r}, not one id: an id is letters, digits and ._~- with no "
                                 "space (BloodImage_00000). The urls are id lists, one id per line; the images and "
                                 "XMLs are named by params.images and params.annotations, with {id} where an id "
                                 "goes. A list with a second column (a VOC <class>_trainval.txt) is not read")
            if one in seen:
                raise ValueError(f"id {one!r} is in the lists twice ({seen[one]} and {where}). A plane is an id, so "
                                 "the lists of one array must not share ids: of a VOC ImageSets/Main, trainval.txt "
                                 "is train.txt and val.txt together, so bind trainval.txt and test.txt, or "
                                 "train.txt, val.txt and test.txt")
            seen[one] = where
        held.append(f"{url} ({len(seen) - before})")
    if not seen:
        raise ValueError(f"the id lists hold no id: {', '.join(held)}")
    ids = sorted(seen)
    return ids, f"{len(ids)} ids in {len(urls)} list(s): {', '.join(held)}; the first ids, sorted: {_cut(ids, 5)}"


def _template(value: object, param: str, what: str, example: str, told: str) -> str:
    """`value` as a url with {id} in its path, or an error that says what the param is for."""
    ask = (f"params.{param} is required for {what}: the url of an id's file with {{id}} where the id goes, e.g. "
           f"{example!r}, got {value!r}. The host has no directory index to look the folder up in: take it from "
           f"the deposit's layout. The lists hold {told}")
    if not isinstance(value, str) or "{id}" not in value:
        raise ValueError(ask)
    path = value.find("/", value.find("://") + 3)
    if (not value.startswith(("http://", "https://")) or "::" in value or not 0 < path < value.find("{id}")
            or "{" in value.replace("{id}", "") or "}" in value.replace("{id}", "")):
        raise ValueError(f"params.{param} must be a whole http(s) url of a plain file with {{id}} in its path and "
                         f"no other braces (not a zip member or a glob). {ask}")
    return value


def _whole(node: ElementTree.Element | None, tag: str, where: str) -> int:
    """The whole number in `node`'s child <tag>."""
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text)
    except (TypeError, ValueError):
        raise ValueError(f"{where}: <{tag}> is missing or not a number: {text!r}") from None
    if not value.is_integer():      # NaN and inf are not, either
        raise ValueError(f"{where}: <{tag}> {text!r} is not a whole number of pixels; this snippet reads whole "
                         "pixel coordinates only")
    return int(value)


def _voc(data: bytes, where: str) -> Voc:
    """((height, width) from <size>, the <object> boxes with area, the ones without) of a Pascal VOC annotation,
    each list in file order and each box with its object number in the file, from 1. A box covers the pixels
    [ymin, ymax) x [xmin, xmax); one whose xmin equals its xmax or whose ymin equals its ymax has none. Corners in
    the wrong order and a box that reaches past its image raise."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{where}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{where}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{where}: root element <{root.tag}>, not a Pascal VOC <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", f"{where} <size>"), _whole(size, "width", f"{where} <size>")
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{where}: <size> {nx}x{ny} (width x height) is not an image size")
    boxes: list[Box] = []
    empty: list[Box] = []
    for i, obj in enumerate(root.findall("object"), 1):
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{where}: object {i} has no <name>")
        bb = obj.find("bndbox")
        x0, y0, x1, y1 = (_whole(bb, t, f"{where} object {i} ({label!r}) <bndbox>")
                          for t in ("xmin", "ymin", "xmax", "ymax"))
        said = f"object {i} ({label!r}, x {x0}..{x1}, y {y0}..{y1})"
        if x0 > x1 or y0 > y1:
            raise ValueError(f"{where}: {said} has xmin above xmax or ymin above ymax; this snippet takes a box "
                             "whose two edges meet for one without area, not one whose corners are swapped")
        if x0 < 0 or y0 < 0 or x1 > nx or y1 > ny:
            raise ValueError(f"{where}: {said} reaches past its image, {nx} wide and {ny} high by its <size>; "
                             "this snippet does not cut boxes to the image")
        (empty if x0 == x1 or y0 == y1 else boxes).append((i, label, x0, y0, x1, y1))
    if len(boxes) + len(empty) > ID_MAX:
        raise ValueError(f"{where}: {len(boxes) + len(empty)} objects do not fit uint16 ids")
    return (ny, nx), boxes, empty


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


def _jpeg_header(data: bytes, where: str) -> Header:
    """(height, width, samples, Exif orientation or None) from the segments before the scan of an 8-bit JPEG;
    nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{where} is not a JPEG (it starts {data[:8]!r}); params.images names 8-bit JPEG files")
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
            if data[pos + 4] != 8:
                raise ValueError(f"{where}: {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], orientation)
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{where}: no JPEG start-of-frame segment found")


class _Stack:
    """One id per z plane."""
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

    def __init__(self, io: IO, urls: list[str], hint: str) -> None:
        super().__init__()
        self._io, self._urls, self._hint = io, urls, hint
        ny, nx, self._samples, _ = self._header(0, self._bytes(0))      # the first file, undecoded
        self._size = (ny, nx)
        self.axes = "zcyx" if self._samples == 3 else "zyx"
        self.shape = (len(urls), *((3,) if self._samples == 3 else ()), ny, nx)
        self.dtype = np.dtype("uint8")

    def _bytes(self, k: int) -> bytes:
        return _fetch(self._io, self._urls[k], self._hint).read_bytes()

    def _header(self, k: int, data: bytes) -> Header:
        """The header of file k, which must be a grey or RGB JPEG whose stored pixels are the picture as it is
        shown (no Exif turn)."""
        header = _jpeg_header(data, self._urls[k])
        if header[2] not in (1, 3):
            raise ValueError(f"{self._urls[k]}: a JPEG of {header[2]} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if header[3] not in (None, 1):
            raise ValueError(f"{self._urls[k]}: Exif orientation {header[3]}, so the stored pixels are turned "
                             "against the picture as a viewer shows it; this snippet cannot tell which of the two "
                             "the XML's <size> and box coordinates mean")
        return header

    def _build(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X): its file fetched whole and decoded whole, and held against the first
        file's height, width and samples."""
        url, data = self._urls[k], self._bytes(k)
        ny, nx, samples, _ = self._header(k, data)
        kinds = {1: "grey", 3: "colour"}
        if (ny, nx) != self._size or samples != self._samples:
            raise ValueError(f"{url}: a {kinds[samples]} JPEG of {ny}x{nx} (height x width), but the array's first "
                             f"file ({self._urls[0]}) is {kinds[self._samples]} and {self._size[0]}x"
                             f"{self._size[1]}; an array has one shape, and this snippet reads id lists whose "
                             "images all have it")
        try:
            img = np.asarray(imagecodecs.jpeg_decode(data))
        except (ValueError, RuntimeError) as e:
            raise ValueError(f"{url}: the JPEG does not decode ({e})") from None
        if img.dtype != self.dtype or img.shape != (ny, nx, *((3,) if samples == 3 else ())):
            raise ValueError(f"{url}: decoded as {img.dtype} {img.shape}, not the {ny}x{nx} with {samples} "
                             "sample(s) that its header states")
        return img if samples == 1 else np.moveaxis(img, 2, 0)


class _Boxes(_Stack):
    """The boxes of each XML painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], size: Size, mode: str, classes: list[str]) -> None:
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._class_ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """The boxes with area of file k, filled over the pixels [ymin, ymax) x [xmin, xmax), largest first, so
        the smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. instance:
        the object's 1-based number in the file (a box without area keeps its number, which no pixel then has);
        semantic: 1-based position of the object's name in `classes`."""
        plane = np.zeros(self.shape[1:], self.dtype)
        for i, label, x0, y0, x1, y1 in sorted(self._boxes[k], key=lambda b: (-(b[4] - b[2]) * (b[5] - b[3]), b[0])):
            plane[y0:y1, x0:x1] = i if self._mode == "instance" else self._class_ids[label]
        return plane


def _is_whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _offer(used: Counter[str]) -> str:
    return _cut([f"{label!r} ({n})" for label, n in sorted(used.items())]) or "no object at all"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, classes, declared, count = (p.get(k) for k in ("boxes", "classes", "empty_boxes", "count"))
    if not src.urls:
        raise ValueError("the urls must be the deposit's id lists, one id per line (e.g. a VOC "
                         "ImageSets/Main/trainval.txt and test.txt); got none")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes of the XMLs that "
                         f"params.annotations names; leave it out for the images), got {mode!r}")
    if mode is None and (given := [k for k in LABEL_ONLY if p.get(k) is not None]):
        raise ValueError(f"params.{' and params.'.join(given)} belong to the array of boxes: set params.boxes to "
                         f"one of {BOX_MODES}, or leave them out for the array of images, which takes "
                         "params.images (and params.count) only")
    if mode is not None and p.get("images") is not None:
        raise ValueError("params.images belongs to the array of images. The array of boxes (params.boxes) takes "
                         "params.annotations, and its grid from the <size> of the XMLs: leave params.images out")
    if count is not None and not (_is_whole(count) and count > 0):
        raise ValueError(f"params.count must be a whole number above 0, the number of ids, got {count!r}")
    if declared is not None and not (_is_whole(declared) and declared >= 0):
        raise ValueError(f"params.empty_boxes must be a whole number from 0, got {declared!r}")
    ids, told = _ids(list(src.urls), io)
    if count is not None and count != len(ids):
        raise ValueError(f"params.count is {count}, but the lists hold {told}. A plane is an id: set params.count "
                         f"to {len(ids)} if these are the lists meant, on the images and on their boxes alike")
    if mode is None:
        images = _template(p.get("images"), "images", "the array of images",
                           "https://host/deposit/JPEGImages/{id}.jpg", told)
        return _Images(io, [images.replace("{id}", i) for i in ids],
                       f"params.images is {images!r} and the id is from the lists, so one of the two is wrong")
    xmls = _template(p.get("annotations"), "annotations", "the array of boxes",
                     "https://host/deposit/Annotations/{id}.xml", told)
    hint = f"params.annotations is {xmls!r} and the id is from the lists, so one of the two is wrong"
    parsed: list[Voc] = []
    for i in ids:
        url = xmls.replace("{id}", i)
        parsed.append(_voc(_fetch(io, url, hint).read_bytes(), url))
    sizes = Counter(voc[0] for voc in parsed)
    if len(sizes) > 1:
        first = {size: next(i for i, voc in zip(ids, parsed) if voc[0] == size) for size in sizes}
        raise ValueError(f"the {len(ids)} XMLs state {len(sizes)} image sizes, [height, width]: "
                         + _cut([f"[{ny}, {nx}] ({sizes[ny, nx]} files, the first {first[ny, nx]})"
                                 for ny, nx in sorted(sizes)])
                         + ". An array has one shape, and this snippet reads id lists whose images all have it: "
                         "it has no param that takes the ids of one size")
    told = f"the {len(ids)} XMLs of {xmls!r}"
    wrong: list[str] = []
    used = Counter(box[1] for voc in parsed for boxes in voc[1:] for box in boxes)
    offer = f"{told} use, with their object counts: {_offer(used)}"
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        wrong.append("params.classes is required with params.boxes: every object <name> the XMLs use, as a list "
                     f"of distinct names in class id order, got {classes!r}; {offer}")
    elif unknown := sorted(label for label in used if label not in classes):
        wrong.append(f"params.classes {classes} lacks {unknown}; {offer}")
    empty = [f"{xmls.replace('{id}', i)} object {n} of {len(voc[1]) + len(voc[2])} ({label!r}, x {x0}..{x1}, "
             f"y {y0}..{y1})" for i, voc in zip(ids, parsed) for n, label, x0, y0, x1, y1 in voc[2]]
    if len(empty) != (declared or 0):
        wrong.append(f"params.empty_boxes is {declared!r}, but {told} hold {len(empty)} box(es) whose xmin equals "
                     f"xmax or whose ymin equals ymax, among {sum(used.values())} objects"
                     + (f": {_cut(empty, EMPTY_SHOWN)}" if empty else "")
                     + ". Such a box has no area: it covers no pixel and is left out, the other objects keeping "
                     f"their object numbers. Set params.empty_boxes to {len(empty)} to say that these are left out"
                     + ("" if empty else " (or drop it)"))
    if wrong:
        raise ValueError(" ALSO: ".join(wrong))
    return _Boxes([voc[1] for voc in parsed], next(iter(sizes)), mode, classes)
