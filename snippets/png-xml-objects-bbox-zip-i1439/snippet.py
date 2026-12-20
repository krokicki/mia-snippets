"""The boxes of PNG images in one zip, from one XML per image that lists its objects as
`<annotation><objects><object><id/><name/><bbox><xmin/><xmax/><ymin/><ymax/></bbox></object></objects></annotation>`:
each image's boxes rasterised on that image's z plane, filled with an object number (`boxes: instance`) or a
class id (`boxes: semantic`).

This is not Pascal VOC, whose objects are children of `<annotation>` with a `<bndbox>`: here they lie in one
`<objects>` element, the box is a `<bbox>` whose corners are the first and the last pixel column and row of the
object (0-based, both inside the box), and each object carries a numeric class `<id>` beside its `<name>`.

The one url names the zip. `params.images` chooses the images and `params.annotations` their XMLs, paired by
file name; z plane k is the k-th image in the order of the member names as strings (`images/1.png`,
`images/100.png`, `images/1001.png`), which is the order a reader of the images that sorts a glob's matches
gives them. No image is read: every XML states its image's `<size>`, and all must state one.

`open_array` reads the zip's directory and every matched XML, in as few requests as the 1 MiB blocks they lie in
need (the last MiB of the zip in one, where the directory is and small members stored last are); `read` paints
the region it is asked for and reads nothing.
"""
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, Iterator
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
OWN_IDS = "id"          # params.classes: the XMLs' own <id> is the class id
GLOB_CHARS = "*?["
BLOCK = 1 << 20         # io keeps what it reads in blocks of this size; adjacent ones it lacks are one request,
PIECE = 8 * BLOCK       # up to this many bytes
SLACK = 1024            # allowed for a local header's extra field, whose length the zip's directory does not give
SHOWN = 40              # folders or file names listed in an error before it is cut
SHOWN_CLASSES = 300     # class names: the binding copies them from the error, so they are not cut early
TOP = 65535             # the largest id a uint16 plane holds

# name, <id> as written (None when absent), then xmin, ymin, xmax, ymax cut to the image, both corners inside the
# box, and the area of the box as the XML gives it
Obj = tuple[str, str | None, int, int, int, int, int]
# the value a box is filled with, then xmin, ymin, xmax, ymax as in Obj
Fill = tuple[int, int, int, int, int]


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read from: by range where the server allows, else staged whole (a
    deflated inner zip, a server that ignores Range, which its first read shows). Its last MiB is read first,
    in one piece: the directory is there, which zipfile otherwise reads as the last of io's blocks and then the
    one before, a request each."""
    try:
        fh = io.open(url)
        fh.seek(max(0, fh.seek(0, 2) - BLOCK))
        fh.read()
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    try:
        return ZipFile(fh), fh
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the one url of this snippet is the zip that holds the images "
                         "and their XMLs") from e


def _inflated(piece: bytes, at: int, info: ZipInfo) -> bytes | None:
    """The member whose local header is at `at` in `piece`, a part of the zip: inflated and checked against the
    directory's size and CRC. None where the piece does not hold it whole (an extra field longer than SLACK) or
    it is not what the directory says or not plainly stored or deflated: zipfile reads it then, or says why
    not."""
    head = piece[at:at + 30]
    if (len(head) < 30 or head[:4] != b"PK\x03\x04" or info.flag_bits & 1
            or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
        return None
    start = at + 30 + int.from_bytes(head[26:28], "little") + int.from_bytes(head[28:30], "little")
    data = piece[start:start + info.compress_size]
    if len(data) < info.compress_size:
        return None
    if info.compress_type == ZIP_DEFLATED:
        try:
            data = zlib.decompressobj(-15).decompress(data, info.file_size + 1)     # no more than it should hold
        except zlib.error:
            return None
    return data if len(data) == info.file_size and zlib.crc32(data) == info.CRC else None


def _members(zf: ZipFile, fh: BinaryIO, infos: list[ZipInfo], url: str) -> Iterator[tuple[ZipInfo, bytes]]:
    """Each of the members `infos` with its bytes, in the order the zip stores them. The zip is read in runs of
    members that lie less than one of io's blocks apart, PIECE at most, one read each: such a run is adjacent
    blocks, which io asks for in one request, where reading member by member is a request per block; and no
    block is asked for that holds none of the members. Blocks the job holds already cost nothing."""
    spans = sorted(((info.header_offset, min(zf.start_dir, info.header_offset + 30 + len(info.filename.encode())
                                             + SLACK + info.compress_size), info) for info in infos),
                   key=lambda span: span[:2])
    runs: list[list[tuple[int, int, ZipInfo]]] = []
    for span in spans:
        if runs and span[0] - runs[-1][-1][1] < BLOCK and span[1] - runs[-1][0][0] <= PIECE:
            runs[-1].append(span)
        else:
            runs.append([span])
    for run in runs:
        start = run[0][0]
        fh.seek(start)
        piece = fh.read(max(end for _, end, _ in run) - start)
        for at, _, info in run:
            data = _inflated(piece, at - start, info)
            if data is None:
                try:
                    data = zf.read(info)
                except (BadZipFile, zlib.error, NotImplementedError, RuntimeError) as e:
                    raise ValueError(f"{url}::{info.filename}: the zip member cannot be read: {e}") from e
            yield info, data


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `images/12.png` and `xmls/12.xml` give 12."""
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
    """The members `pattern` matches, by stem, in the order of the member names as strings. A missing pattern,
    one that matches nothing and one that matches two files of one stem raise, naming what the zip holds."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.{param} is required: an fnmatch pattern over the zip's member names for {what}. "
                         f"{url} holds: {_offers(names)}")
    by_stem: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _stem(name) in by_stem:
            raise ValueError(f"params.{param} {pattern!r} matches two files named {_stem(name)!r} "
                             f"({by_stem[_stem(name)]}, {name}); an image and its XML are paired by file name, so "
                             f"a pattern takes one folder. {url} holds: {_offers(names)}")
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


def _children(node: ElementTree.Element) -> str:
    return ", ".join(f"<{tag}> ({n})" for tag, n in sorted(Counter(c.tag for c in node).items())) or "nothing"


def _objects(data: bytes, name: str) -> tuple[tuple[int, int], list[Obj]]:
    """(height, width) from <size> and the objects of <objects>, in file order. A box is cut to the image: its
    part beyond an edge is no pixel of the file. One that keeps no pixel raises. <filename>, <segmented> and
    <depth> are not read."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{name}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{name}: not an XML file ({e})") from None
    if root.tag != "annotation":
        raise ValueError(f"{name}: root element <{root.tag}>, not <annotation>")
    size = root.find("size")
    ny, nx = _whole(size, "height", name), _whole(size, "width", name)
    if ny <= 0 or nx <= 0:
        raise ValueError(f"{name}: <size> {nx}x{ny} (width x height) is not an image size")
    holder = root.find("objects")
    if holder is None:
        raise ValueError(f"{name}: no <objects> element in <annotation>, which holds {_children(root)}. This "
                         "snippet reads the objects listed as <objects><object><name/><bbox>..., an image "
                         "without objects having an empty <objects>; <object> elements directly in <annotation> "
                         "with a <bndbox> are Pascal VOC, which other snippets read")
    found: list[Obj] = []
    for obj in holder.findall("object"):
        n = len(found) + 1
        label = (obj.findtext("name") or "").strip()
        if not label:
            raise ValueError(f"{name}: object {n} has no <name>")
        bb = obj.find("bbox")
        if bb is None:
            raise ValueError(f"{name}: object {n} ({label!r}) has no <bbox>; it holds {_children(obj)}")
        x0, x1, y0, y1 = (_whole(bb, tag, name) for tag in ("xmin", "xmax", "ymin", "ymax"))
        cut = (max(x0, 0), max(y0, 0), min(x1, nx - 1), min(y1, ny - 1))
        if cut[0] > cut[2] or cut[1] > cut[3]:
            raise ValueError(f"{name}: box {n} ({label!r}, x {x0}..{x1}, y {y0}..{y1}) is empty or lies outside "
                             f"the {nx}x{ny} (width x height) image")
        ident = obj.findtext("id")
        found.append((label, ident.strip() if ident is not None else None, *cut, (x1 - x0 + 1) * (y1 - y0 + 1)))
    return (ny, nx), found


def _asked(index: int | slice, size: int) -> tuple[np.ndarray, bool]:
    """The pixel coordinates along one axis that a region asks for, and whether the axis stays in the answer (a
    slice keeps it, an index drops it). An index out of range raises IndexError, as numpy."""
    if isinstance(index, slice):
        return np.arange(size)[index], True
    return np.arange(size)[index].reshape(1), False


class _Boxes:
    """The boxes of each image painted on its plane: zyx, uint16, 0 where no box is."""
    # a read costs no bytes: the boxes were read at open, and only the region asked for is painted. `plane`, as the
    # images of these planes are a file each: a job then takes a plane of boxes whole, as it takes its image
    access = "plane"
    voxel_size_nm = None        # the XMLs state none
    axes = "zyx"
    dtype = np.dtype("uint16")

    def __init__(self, planes: list[list[Fill]], size: tuple[int, int]):
        self._planes = planes
        self.shape = (len(planes), *size)

    def _paint(self, k: int, ys: np.ndarray, xs: np.ndarray, out: np.ndarray) -> None:
        """Plane k's boxes on `out`, whose pixel (i, j) is the plane's (ys[i], xs[j]); a box covers the rows
        ymin..ymax and the columns xmin..xmax, both ends included. The fills come largest box first, so each
        is painted over the ones before it."""
        for value, x0, y0, x1, y1 in self._planes[k]:
            rows, cols = (ys >= y0) & (ys <= y1), (xs >= x0) & (xs <= x1)
            if rows.any() and cols.any():
                out[np.ix_(rows, cols)] = value

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, keep_y = _asked(region.get("y", slice(None)), self.shape[1])
        xs, keep_x = _asked(region.get("x", slice(None)), self.shape[2])
        z = region.get("z", slice(None))
        planes = range(self.shape[0])[z]        # IndexError when an index is out of range, as numpy
        stack = isinstance(z, slice)
        out = np.zeros((len(planes) if stack else 1, len(ys), len(xs)), self.dtype)
        for i, k in enumerate(planes if stack else [planes]):
            self._paint(k, ys, xs, out[i])
        return out[slice(None) if stack else 0, slice(None) if keep_y else 0, slice(None) if keep_x else 0]


def _member(url: str) -> str | None:
    """The part of a url after `::` (a zip member), or None."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return None if at < 0 else url[at + 2:]


def _class_ids(classes: object, objects: list[Obj], where: str) -> dict[str, int]:
    """The class id of each <name> the matched XMLs use: its position in the list `classes`, from 1, or, for
    `classes: id`, the <id> the XMLs give it. A missing choice, a name that the list lacks and <id>s that are no
    class ids (not whole numbers 1..65535, one id for two names, two ids for one name) raise with every name, its
    <id> and its object count."""
    ids: dict[str, Counter[str]] = {}
    for label, ident, *_ in objects:
        ids.setdefault(label, Counter())[ident if ident is not None else "none"] += 1
    offer = (f"The XMLs matched by {where} use, with the <id> beside each <name> and its object count: "
             + _cut([f"{label!r} (<id> {' and '.join(sorted(given))}, {sum(given.values())} objects)"
                     for label, given in sorted(ids.items())], SHOWN_CLASSES))
    if classes == OWN_IDS:
        own: dict[str, int] = {}
        names: dict[int, str] = {}
        for label, given in sorted(ids.items()):
            texts = sorted(given)
            if len(texts) > 1 or not (texts[0].isascii() and texts[0].isdigit() and 1 <= int(texts[0]) <= TOP):
                raise ValueError(f"params.classes '{OWN_IDS}' takes each object's <id> as its class id, but {label!r} "
                                 f"has <id> {' and '.join(texts)}: a class id is one whole number from 1 to {TOP} "
                                 f"per name. A list of the names gives each its position as id instead. {offer}")
            own[label] = int(texts[0])
            if names.setdefault(own[label], label) != label:
                raise ValueError(f"params.classes '{OWN_IDS}' takes each object's <id> as its class id, but <id> "
                                 f"{own[label]} is given to {names[own[label]]!r} and to {label!r}. A list of the "
                                 f"names gives each its position as id instead. {offer}")
        return own
    if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
            and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes is required with boxes: semantic, got {classes!r}. Either the string "
                         f"'{OWN_IDS}', which fills a box with the <id> its object has in the XML (the files' own "
                         "class numbers, where each name has one), or a list of distinct names, every <name> the "
                         f"XMLs use, which fills it with the name's position in the list, from 1. {offer}")
    if len(classes) > TOP:
        raise ValueError(f"params.classes has {len(classes)} names; a uint16 plane holds ids up to {TOP}")
    unknown = sorted(set(ids) - set(classes))
    if unknown:
        raise ValueError(f"params.classes {classes} lacks {unknown}, which the XMLs use. {offer}")
    return {label: i + 1 for i, label in enumerate(classes)}


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    mode, classes, count = params.get("boxes"), params.get("classes"), params.get("count")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their XMLs (got "
                         f"{list(src.urls)}); the member patterns go in params.images and params.annotations")
    if mode not in BOX_MODES:
        raise ValueError(f"params.boxes is required, one of {BOX_MODES}: 'instance' fills each box with its "
                         "object's number in its XML (from 1, in file order), 'semantic' with its class id "
                         f"(params.classes); got {mode!r}. This snippet gives the boxes only, not the images")
    if mode == "instance" and classes is not None:
        raise ValueError("params.classes says which class id a name gets and goes with boxes: semantic; with "
                         "boxes: instance a box holds its object's number, so leave classes out")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count >= 1):
        raise ValueError(f"params.count must be the number of z planes (images) the array is to have, got {count!r}")
    url = src.urls[0]
    zf, fh = _open_zip(url, io)
    names = [n for n in zf.namelist() if not n.endswith("/")]
    images = _pick(names, params.get("images"), "images",
                   "the images whose planes the boxes are painted on, e.g. 'images/*.png'", url)
    xmls = _pick(names, params.get("annotations"), "annotations",
                 "the XMLs, one per image and named like it, e.g. 'xmls/*.xml'", url)
    lone_images, lone_xmls = sorted(set(images) - set(xmls)), sorted(set(xmls) - set(images))
    if lone_images or lone_xmls:
        raise ValueError(f"{url}: params.images and params.annotations do not hold the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no XML ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_xmls)} of {len(xmls)} XMLs have no image ({_cut(lone_xmls) or 'none'}). "
                         "A plane is an image and the XML of its name, so both patterns must match the same "
                         f"names. The zip holds: {_offers(names)}")
    stems = list(images)        # in the order of the image member names: plane k is stems[k]
    if count is not None and len(stems) != count:
        raise ValueError(f"params.count is {count}, but params.images {params.get('images')!r} chooses "
                         f"{len(stems)} images: the first is {images[stems[0]]!r}, the last "
                         f"{images[stems[-1]]!r}. Each image is one z plane")
    parsed: dict[str, tuple[tuple[int, int], list[Obj]]] = {}
    for info, data in _members(zf, fh, [zf.getinfo(xmls[stem]) for stem in stems], url):
        parsed[_stem(info.filename)] = _objects(data, f"{url}::{info.filename}")
    sizes = Counter(parsed[stem][0] for stem in stems)
    if len(sizes) > 1:
        first = {size: next(images[stem] for stem in stems if parsed[stem][0] == size) for size in sizes}
        raise ValueError(f"the XMLs matched by {params.get('annotations')!r} state {len(sizes)} image sizes, and "
                         "an array has one shape. Their <size> as height x width: "
                         + _cut([f"{ny}x{nx} ({n} files, the first {first[ny, nx]})" for (ny, nx), n
                                 in sorted(sizes.items(), key=lambda item: (-item[1], item[0]))], SHOWN_CLASSES)
                         + ". params.images and params.annotations must choose the files of one size")
    most = max(stems, key=lambda stem: len(parsed[stem][1]))
    if len(parsed[most][1]) > TOP:
        raise ValueError(f"{url}::{xmls[most]}: {len(parsed[most][1])} objects in one file; a uint16 plane holds "
                         f"ids up to {TOP}")
    ids = None if mode == "instance" else _class_ids(
        classes, [obj for stem in stems for obj in parsed[stem][1]], f"{params.get('annotations')!r}")
    planes: list[list[Fill]] = []
    for stem in stems:
        found = parsed[stem][1]
        # largest box first (by the area the XML gives, before the cut to the image), so the smaller of two
        # overlapping boxes is on top; file order breaks ties, the later box on top
        planes.append([(n + 1 if ids is None else ids[found[n][0]], *found[n][2:6])
                       for n in sorted(range(len(found)), key=lambda n: -found[n][6])])
    return _Boxes(planes, next(iter(sizes)))
