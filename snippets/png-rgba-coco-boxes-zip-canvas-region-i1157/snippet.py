"""PNG images with or without an alpha sample, of differing height and width, chosen by glob from the members of
one zip, one image per z plane on a canvas, and the `bbox` annotations of an MS COCO JSON painted on the same
planes. The COCO file is the second url: a file of its own or a member of any zip, the images' or another.

An array has one shape, so every plane is `params.canvas` (height, width): a picture's pixels sit unchanged in
the centre of its plane and the rest of the plane is 0. Nothing is resampled. The first url is the zip and
`params.glob` picks the PNGs in it, sorted by member name: `zcyx` with c = R, G, B for colour files, `zyx` for
grey ones. An alpha sample is not a channel: it says where the file's picture is, so a pixel of alpha 0 is 0 and
every other pixel keeps its stored colour. With `params.boxes` the array is instead the boxes of the COCO file,
`zyx`: each `[x, y, width, height]` of an image is filled on that image's plane, moved as its picture is.

The COCO file states every image's height and width in `images[]` (found by file name without folders), so
`open_array` reads no PNG but the start of the array's first. Where `images[]` also state an `annotated_xyxy`
[x0, y0, x1, y1] smaller than the image, the rest of that image is context that nobody annotated, and
`params.region` says what a plane holds: 'annotated' the annotated rectangle alone (rows y0 .. y1 - 1, columns
x0 .. x1 - 1, and the boxes cut to it), 'image' the whole image. `larger_than` and `oversize` divide one glob's
pictures by size into arrays with tight canvases, and `count` pins the number of planes.

`read` fetches the PNG of each plane whose picture the region touches, one zip member a request; a region that
lies in the 0 around a picture, and a plane of boxes, cost nothing.
"""
import json
import math
import struct
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
REGIONS = ("annotated", "image")
SHOWN = 30                  # folders, names or boxes listed in an error before it is cut
ID_MAX = 65535              # the boxes are uint16
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 26               # signature, IHDR length and tag, width, height, bit depth, colour type
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
STORED = {0: 1, 2: 3, 4: 2, 6: 4}       # the colour types read -> samples a pixel stores
ALPHA = (4, 6)              # ... of which those whose last sample is alpha, which is no channel of the array
SLACK = 1024                # bytes allowed for a local header's extra field beyond the directory's
INFLATE = 4096              # bytes of a deflated member that are inflated for its first PNG_HEAD bytes
LEVELS = (25, 50, 75, 90, 99)   # the canvas error says how many pictures a canvas at each of these percentiles holds

Size = tuple[int, int]      # height, width


class _Zip(NamedTuple):
    url: str
    file: BinaryIO                  # the zip's bytes, read by range (or the staged zip)
    infos: dict[str, ZipInfo]       # its files by member name


class _Head(NamedTuple):
    """What the start of a PNG says."""
    size: Size
    bits: int
    colour: int

    @property
    def kind(self) -> str:
        return f"{self.bits}-bit {COLOURS.get(self.colour, f'colour type {self.colour}')}"

    @property
    def samples(self) -> int:
        """The colour samples per pixel: the stored ones without an alpha."""
        return STORED[self.colour] - (self.colour in ALPHA)


class _Picture(NamedTuple):
    """What one plane holds: a PNG, or the rectangle of it that its images[] entry says was annotated."""
    name: str           # the zip member
    image_id: int       # the id annotations name it by
    full: Size          # the PNG's height and width, as images[] state them
    top: int            # the picture's first row and column in the PNG
    left: int
    size: Size          # the picture's height and width


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _base(name: str) -> str:
    return name.replace("\\", "/").rpartition("/")[2]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _pair(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) and v > 0 for v in value)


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


def _jsons(names: list[str]) -> str:
    return _cut([repr(n) for n in sorted(names) if n.lower().endswith(".json")]) or "none"


def _open_zip(url: str, io: IO) -> _Zip:
    """The zip's directory, read by range; where the server gives no range the zip is staged whole."""
    try:
        try:
            f = io.open(url)
            infos = ZipFile(f).infolist()
        except NeedsFetch:
            f = open(io.fetch(url), "rb")
            infos = ZipFile(f).infolist()
    except BadZipFile as e:
        raise ValueError(f"{url} is not read as a zip ({e}); the first url is the zip that holds the PNGs") from e
    return _Zip(url, f, {i.filename: i for i in infos if not i.is_dir()})


def _file(url: str, io: IO) -> Path:
    """The whole file or zip member at `url`, staged: a member is one request for its own bytes, which the harness
    inflates and checks against the zip's CRC. Where the server gives no range, the zip is staged whole once and
    the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        container, member = _split(url)
        if member is None:
            raise
        io.fetch(container)
        return io.fetch(url)


# -- PNG headers

def _ihdr(png: bytes, name: str) -> _Head:
    """Height, width, bit depth and colour type from the first PNG_HEAD bytes of a file; nothing is decoded."""
    if len(png) < PNG_HEAD or png[:8] != PNG_MAGIC or png[12:16] != b"IHDR":
        raise ValueError(f"{name} is not a PNG (starts {png[:8]!r}); the glob matches PNGs only")
    w, h, bits, colour = struct.unpack(">IIBB", png[16:PNG_HEAD])
    if not h or not w:
        raise ValueError(f"{name}: its PNG header gives the size {h}x{w} (height x width)")
    if colour not in STORED or bits not in (8, 16):
        raise ValueError(f"{name}: a {_Head((h, w), bits, colour).kind} PNG; this snippet reads 8- and 16-bit grey "
                         "and RGB PNGs, with or without an alpha sample, since the decoder would rescale 1-, 2- and "
                         "4-bit samples and replace palette indices by colours")
    return _Head((h, w), bits, colour)


def _start(z: _Zip, name: str, io: IO) -> _Head:
    """The PNG header of one member, from one short read of the zip at its place; a member whose header that
    read does not hold (a longer local header, a deflate stream that needs more input, a member that is not
    plain) is fetched whole."""
    info, url = z.infos[name], f"{z.url}::{name}"
    png = None
    if not info.flag_bits & 1 and info.compress_type in (ZIP_STORED, ZIP_DEFLATED):
        data = PNG_HEAD if info.compress_type == ZIP_STORED else min(info.compress_size, INFLATE)
        z.file.seek(info.header_offset)
        buf = z.file.read(30 + len(info.filename.encode()) + len(info.extra) + SLACK + data)
        if len(buf) >= 30 and buf[:4] == b"PK\x03\x04":
            at = 30 + sum(struct.unpack("<2H", buf[26:30]))
            want = min(PNG_HEAD, info.file_size)
            if info.compress_type == ZIP_STORED:
                png = buf[at:at + want]
            else:
                try:
                    png = zlib.decompressobj(-15).decompress(buf[at:at + data], want)
                except zlib.error:
                    png = None
            if png is not None and len(png) != want:
                png = None
    if png is None:
        with _file(url, io).open("rb") as fh:
            png = fh.read(PNG_HEAD)
    return _ihdr(png, url)


# -- the COCO file

def _document(url: str, z: _Zip, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url, or a member of the images' zip or of another), parsed."""
    container, member = _split(url)
    if member is not None and container == z.url and member not in z.infos:
        raise ValueError(f"the second url names the COCO JSON, but {z.url} has no member {member!r}; its .json "
                         f"members: {_jsons(list(z.infos))}. A COCO file in another zip is "
                         "`<that zip's url>::<member>`")
    try:
        path = _file(url, io)
    except KeyError as e:       # the harness: no such member in the zip
        if member is None:
            raise
        names = [n for n in io.list(container) if not n.endswith("/")]
        raise ValueError(f"the second url names the COCO JSON, but {container} has no member {member!r}; its .json "
                         f"members: {_jsons(names)}") from e
    try:
        doc = json.loads(path.read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the second url is the COCO JSON") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{url}: not a COCO JSON (an object with an `images` list)")
    return doc


def _listed(doc: dict, names: list[str], glob: str, region: str | None, where: str) -> list[_Picture]:
    """The picture of each member, from the images[] entry that has its file name (without folders): the id, the
    height and width, and the rectangle `region` chooses. A member that images[] does not list raises; an entry
    that no member has is not in the array."""
    entries: dict[str, list[dict]] = {}
    for entry in doc["images"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str) and entry["file_name"]):
            raise ValueError(f"{where}: an images[] entry without a file_name: {str(entry)[:200]}")
        entries.setdefault(_base(entry["file_name"]), []).append(entry)
    bases = Counter(_base(name) for name in names)
    twice = sorted(base for base, n in bases.items() if n > 1)
    if twice:
        raise ValueError(f"params.glob {glob!r} matches several files named {_cut([repr(b) for b in twice])}; the "
                         "COCO file names an image by its file name without folders, so the glob matches one folder")
    lone = [name for name in names if _base(name) not in entries]
    if lone:
        shown = [repr(e[0]["file_name"]) for e in list(entries.values())[:3]]
        raise ValueError(f"params.glob {glob!r} matches {len(names)} files and {len(lone)} of them are not a "
                         f"file_name (without folders) of the {len(entries)} images[] entries of {where} (such as "
                         f"{', '.join(shown)}): {_cut([repr(n) for n in lone])}. Every plane's size comes from "
                         "its images[] entry, so the glob matches the images this COCO file lists and no others")
    found: list[tuple[str, int, Size, tuple[int, int, int, int] | None]] = []
    seen: dict[int, str] = {}
    for name in names:
        base = _base(name)
        if len(entries[base]) != 1:
            raise ValueError(f"{where}: {len(entries[base])} images[] entries have the file name {base!r} (without "
                             "folders); the image's size and boxes are then not one")
        entry = entries[base][0]
        if not (_whole(entry.get("id")) and all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width"))):
            raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number id, height and width: "
                             f"{str(entry)[:200]}")
        if entry["id"] in seen:
            raise ValueError(f"{where}: images[] gives the id {entry['id']} to {seen[entry['id']]!r} and to "
                             f"{base!r}; an annotation names its image by id")
        seen[entry["id"]] = base
        h, w = entry["height"], entry["width"]
        rect = entry.get("annotated_xyxy")
        if rect is not None:
            if not (isinstance(rect, list) and len(rect) == 4 and all(_whole(v) for v in rect)
                    and 0 <= rect[0] < rect[2] <= w and 0 <= rect[1] < rect[3] <= h):
                raise ValueError(f"{where}: the images[] entry of {base!r} ({h}x{w}, height x width) has the "
                                 f"annotated_xyxy {str(rect)[:80]}, which is not [x0, y0, x1, y1] in whole pixels "
                                 "with 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height")
            rect = (rect[0], rect[1], rect[2], rect[3])
        found.append((name, entry["id"], (h, w), rect))
    stated = [f for f in found if f[3] is not None]
    part = [f for f in stated if f[3] != (0, 0, f[2][1], f[2][0])]
    if region is None and part:
        name, _, (h, w), rect = part[0]
        raise ValueError(f"params.region is missing: {len(part)} of the {len(names)} images that params.glob "
                         f"{glob!r} matches have in {where} an `annotated_xyxy` [x0, y0, x1, y1] smaller than the "
                         f"image (such as {_base(name)!r}: {list(rect or ())} of {h}x{w}, height x width), and the "
                         "rest of such an image is context that has no annotations. params.region 'annotated' makes "
                         "each plane the annotated rectangle of its image (rows y0 .. y1 - 1, columns x0 .. x1 - 1) "
                         "with the boxes cut to it; 'image' makes it the whole image, and a plane of boxes then "
                         "shows the unannotated context as background. Images and their boxes take the same")
    if region is not None and not stated:
        raise ValueError(f"params.region {region!r} chooses between an image and its `annotated_xyxy`, which no "
                         f"images[] entry of {where} that params.glob {glob!r} matches states: leave it out")
    out = []
    for name, image_id, (h, w), rect in found:
        x0, y0, x1, y1 = rect if rect is not None and region == "annotated" else (0, 0, w, h)
        out.append(_Picture(name, image_id, (h, w), y0, x0, (y1 - y0, x1 - x0)))
    return out


def _categories(doc: dict, where: str) -> dict[int, str]:
    """categories[] as id -> name, for the ids a box can be filled with."""
    if not isinstance(doc.get("categories"), list):
        raise ValueError(f"{where}: no `categories` list; params.boxes 'semantic' fills a box with its category_id, "
                         "which must be an id of categories[]")
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id"))):
            raise ValueError(f"{where}: a categories[] entry without a whole-number id: {str(c)[:200]}")
        out[c["id"]] = str(c.get("name"))
    return out


def _boxes(doc: dict, pictures: list[_Picture], mode: str, where: str) -> list[np.ndarray]:
    """Per plane, the boxes of its image as rows (y0, x0, y1, x1, value) in the picture's pixels and in painting
    order: largest first, by the area width * height of the `bbox`, annotations[] order among equals.

    A `bbox` is COCO's [x, y, width, height] in image pixels, x right and y down from the image's top left corner,
    whole or fractional. It covers the pixels whose centre lies in it: [ceil(y - 0.5), ceil(y + height - 0.5)) x
    [ceil(x - 0.5), ceil(x + width - 0.5)), which for whole numbers is rows y .. y + height - 1 and columns
    x .. x + width - 1. The part beyond the picture (the image, or its annotated rectangle) is cut. A box that
    keeps no pixel raises."""
    if not isinstance(doc.get("annotations"), list):
        raise ValueError(f"{where}: no `annotations` list, so there are no boxes to paint")
    known = _categories(doc, where) if mode == "semantic" else {}
    offer = f"{where} has the categories (id: name) " + _cut([f"{i}: {n!r}" for i, n in sorted(known.items())])
    plane_of = {p.image_id: k for k, p in enumerate(pictures)}
    rows: list[list[tuple[float, int, int, int, int, int]]] = [[] for _ in pictures]
    number = [0] * len(pictures)    # annotations met so far, per image
    lost: list[str] = []
    for a in doc["annotations"]:
        # an annotation of an image that is not in this array, or of none, is not painted, whatever it holds
        if not isinstance(a, dict) or not _whole(a.get("image_id")) or a["image_id"] not in plane_of:
            continue
        k = plane_of[a["image_id"]]
        p = pictures[k]
        number[k] += 1              # counted before any test, so a box's number is its place in annotations[]
        (ny, nx), (fy, fx) = p.size, p.full
        of = (f"{fy}x{fx}" if p.size == p.full else
              f"{fy}x{fx}, of which the plane holds rows {p.top} .. {p.top + ny - 1} and columns {p.left} .. "
              f"{p.left + nx - 1}")
        at = f"annotation {a.get('id')} of {_base(p.name)!r} (number {number[k]} of its image, {of})"
        bbox = a.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in bbox):
            raise ValueError(f"{where}: {at}: bbox is not a list of four numbers: {str(bbox)[:80]}")
        x, y, w, h = bbox
        if w < 0 or h < 0:
            raise ValueError(f"{where}: {at}: bbox {bbox}, read as [x, y, width, height], has a negative width or "
                             "height; this snippet reads COCO's [x, y, width, height] and no corner pairs")
        if mode == "instance":
            value = number[k]
            if value > ID_MAX:
                raise ValueError(f"{where}: {at}: the image has more than {ID_MAX} annotations, which do not fit "
                                 "uint16")
        else:
            value = a.get("category_id")
            if not _whole(value) or value not in known or not 1 <= value <= ID_MAX:
                raise ValueError(f"{where}: {at} has category_id {value!r}, which is not an id of categories[] in "
                                 f"1..{ID_MAX} (0 is the background of the planes); params.boxes 'instance' needs "
                                 f"no category. {offer}")
        y0, x0 = max(math.ceil(y - 0.5) - p.top, 0), max(math.ceil(x - 0.5) - p.left, 0)
        y1, x1 = min(math.ceil(y + h - 0.5) - p.top, ny), min(math.ceil(x + w - 0.5) - p.left, nx)
        if not (y0 < y1 and x0 < x1):
            lost.append(f"{at}: bbox {bbox}")
            continue
        rows[k].append((float(w) * float(h), y0, x0, y1, x1, value))
    if lost:
        raise ValueError(f"{where}: {len(lost)} of the boxes of the array's {len(pictures)} images, read as "
                         "[x, y, width, height], cover no pixel of what the plane holds of their image (no width "
                         f"or height, or outside it): {_cut(lost)}. This snippet leaves out no box")
    out = []
    for boxes in rows:
        ordered = sorted(boxes, key=lambda b: -b[0])    # stable: of two equal boxes the later one is painted last
        out.append(np.array([b[1:] for b in ordered], np.int64).reshape(-1, 5))
    return out


# -- the canvas

def _spread(sizes: list[Size], chosen: str) -> str:
    """What a canvas is chosen from: the canvas that holds all the pictures, how many there are, the range of
    their heights and widths, and how many of them some smaller canvases hold (for size classes)."""
    hs, ws = sorted(s[0] for s in sizes), sorted(s[1] for s in sizes)
    at = [max(0, -(-len(sizes) * q // 100) - 1) for q in LEVELS]
    smaller = [c for c in dict.fromkeys((hs[i], ws[i]) for i in at) if c != (hs[-1], ws[-1])]
    holds = [f"[{h}, {w}] holds {sum(1 for s in sizes if s[0] <= h and s[1] <= w)}" for h, w in smaller]
    return (f"canvas [{hs[-1]}, {ws[-1]}] is the smallest that holds the {len(sizes)} picture"
            f"{'s' if len(sizes) > 1 else ''} {chosen} (heights {hs[0]} to {hs[-1]}, widths {ws[0]} to {ws[-1]}"
            + (f"; of smaller canvases, {', '.join(holds)}" if holds else "") + ")")


def _span(index: int | slice, n: int) -> tuple[int, int] | None:
    """The lowest and the highest of the indices that `index` selects along an axis of length n, None for none."""
    chosen = range(n)[index]        # IndexError when a whole number is out of range, like numpy
    if not isinstance(chosen, range):
        return chosen, chosen
    return (min(chosen[0], chosen[-1]), max(chosen[0], chosen[-1])) if len(chosen) else None


# -- the arrays

class _Stack:
    """One picture per z plane, each in the centre of a canvas."""
    access = "plane"            # any y/x region of a picture costs its whole file; see the README for the boxes
    voxel_size_nm = None        # COCO states no pixel size, and a PNG's pHYs chunk (a print density) is not read

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, pictures: list[_Picture], canvas: Size) -> None:
        self._pictures, self._canvas = pictures, canvas
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its c planes are read in turn

    def _corner(self, k: int) -> Size:
        """Where picture k's first row and column lie in its plane."""
        (h, w), (H, W) = self._pictures[k].size, self._canvas
        return (H - h) // 2, (W - w) // 2

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _view(self, k: int, idx: tuple[int | slice, ...]) -> np.ndarray:
        """The region `idx` (([c,] y, x)) of plane k. A region that selects nothing of the picture is 0, and the
        plane is not built for it."""
        last = self._last
        if last is None or last[0] != k:
            (y, x), (h, w) = self._corner(k), self._pictures[k].size
            rows, cols = _span(idx[-2], self._canvas[0]), _span(idx[-1], self._canvas[1])
            if (rows is None or cols is None or rows[1] < y or rows[0] >= y + h or cols[1] < x
                    or cols[0] >= x + w):
                return np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx]
            last = self._last = (k, self._build(k))
        return last[1][idx]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._view(range(self.shape[0])[z], idx))   # IndexError when out of range, like numpy
        planes = [self._view(k, idx) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[idx].shape), self.dtype)
        return np.stack(planes)


class _Pixels(_Stack):
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) with c = R, G, B for colour files. An alpha sample is
    no channel: a pixel of alpha 0 is 0 in every colour sample, every other pixel keeps its stored samples (PNG
    stores them not multiplied by alpha)."""

    def __init__(self, io: IO, z: _Zip, pictures: list[_Picture], canvas: Size, stated: str) -> None:
        super().__init__(pictures, canvas)
        self._io, self._zip, self._stated = io, z, stated
        self._first = self._check(0, _start(z, pictures[0].name, io))      # the array's bit depth and samples
        samples = self._first.samples
        self.dtype = np.dtype("uint8" if self._first.bits == 8 else "uint16")
        self.axes = "zyx" if samples == 1 else "zcyx"
        self.shape = (len(pictures), *(() if samples == 1 else (samples,)), *canvas)

    def _url(self, k: int) -> str:
        return f"{self._zip.url}::{self._pictures[k].name}"

    def _check(self, k: int, head: _Head) -> _Head:
        """The header of file k, which must be of the size stated for it."""
        full = self._pictures[k].full
        if head.size != full:
            raise ValueError(f"{self._url(k)}: the PNG is {head.size[0]}x{head.size[1]} (height x width) but "
                             f"{self._stated} states {full[0]}x{full[1]} for it; the planes are chosen and placed "
                             "and the boxes cut by the stated size, so the two must agree")
        return head

    def _build(self, k: int) -> np.ndarray:
        """Plane k: picture k in the centre of a canvas of zeros."""
        name, p = self._url(k), self._pictures[k]
        data = _file(name, self._io).read_bytes()
        head = self._check(k, _ihdr(data[:PNG_HEAD], name))
        if (head.bits, head.samples) != (self._first.bits, self._first.samples):
            raise ValueError(f"{name}: a {head.kind} PNG, but the array's first file ({self._pictures[0].name}) is "
                             f"{self._first.kind}; the files of one array agree in bit depth and in colour samples "
                             "(grey or RGB; an alpha sample may come and go)")
        img = np.asarray(imagecodecs.png_decode(data))
        stored = STORED[head.colour]
        if img.dtype != self.dtype or img.shape != head.size + (() if stored == 1 else (stored,)):
            # e.g. a tRNS chunk, which the decoder turns into an alpha sample the IHDR does not announce
            raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, not the {head.kind} "
                             f"{head.size[0]}x{head.size[1]} of its header (a transparency chunk?); not read")
        (h, w), (y, x) = p.size, self._corner(k)
        img = img[p.top:p.top + h, p.left:p.left + w]
        if head.colour in ALPHA:
            # the last sample is alpha, the others colour: a pixel of alpha 0 shows nothing of the file and is 0
            alpha, img = img[..., -1], img[..., :-1]
            if not alpha.all():
                img = img.copy()
                img[alpha == 0] = 0
            if head.samples == 1:
                img = img[..., 0]
        plane = np.zeros(self.shape[1:], self.dtype)
        plane[..., y:y + h, x:x + w] = img if head.samples == 1 else np.moveaxis(img, 2, 0)
        return plane


class _Painted(_Stack):
    """The boxes of each image painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[np.ndarray], pictures: list[_Picture], canvas: Size) -> None:
        super().__init__(pictures, canvas)
        self._boxes = boxes
        self.axes = "zyx"
        self.shape = (len(boxes), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Each box filled over its pixels, largest first, so the smaller of two overlapping boxes is on top; all
        moved by the offset of the picture in its plane."""
        plane = np.zeros(self.shape[1:], self.dtype)
        y, x = self._corner(k)
        for y0, x0, y1, x1, value in self._boxes[k].tolist():
            plane[y + y0:y + y1, x + x0:x + x1] = value
        return plane


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, larger, oversize, count, mode, region = (
        p.get(k) for k in ("glob", "canvas", "larger_than", "oversize", "count", "boxes", "region"))
    urls = list(src.urls)
    if len(urls) not in (1, 2) or _split(urls[0])[1] is not None:
        raise ValueError("the binding gives two urls: first the zip that holds the PNGs (a plain url; its members "
                         "are chosen by params.glob, not by a `::<glob>`), then the COCO JSON (a plain url, or "
                         "`<zip url>::<member>` for a file inside a zip, the images' or another); got "
                         f"{urls}")
    if canvas is not None and not _pair(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if larger is not None and not _pair(larger):
        raise ValueError(f"params.larger_than must be [height, width], two positive whole numbers, got {larger!r}")
    if oversize not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' or left out, got {oversize!r}")
    if count is not None and (not _whole(count) or count < 1):
        raise ValueError(f"params.count must be a positive whole number of planes, got {count!r}")
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (the array is then the boxes; leave it out for "
                         f"the PNGs), got {mode!r}")
    if region is not None and region not in REGIONS:
        raise ValueError(f"params.region must be one of {REGIONS} or left out, got {region!r}")
    z = _open_zip(urls[0], io)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the zip's member names for the PNGs, "
                         f"e.g. 'folder/*.png'. {z.url} holds: {_offers(list(z.infos))}")
    names = sorted(n for n in z.infos if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"params.glob {glob!r} matches no member of {z.url}, which holds: {_offers(list(z.infos))}")
    if len(urls) == 1:
        raise ValueError("the second url is missing: the COCO JSON, whose images[] state the height and width of "
                         "every PNG and whose annotations[] are the boxes, as a plain url or as "
                         f"`<zip url>::<member>` for a file inside a zip, this one or another. The .json members of "
                         f"{z.url}: {_jsons(list(z.infos))}")
    doc = _document(urls[1], z, io)
    pictures = _listed(doc, names, glob, region, urls[1])
    chosen = f"that params.glob {glob!r} matches"
    if region == "annotated":
        chosen += " (each its annotated rectangle)"
    if canvas is None:
        raise ValueError("params.canvas is missing ([height, width] of every plane): "
                         f"{_spread([q.size for q in pictures], chosen)}")
    if larger is not None:
        every, pictures = pictures, [q for q in pictures if q.size[0] > larger[0] or q.size[1] > larger[1]]
        if not pictures:
            raise ValueError(f"every picture fits params.larger_than {larger[0]}x{larger[1]}, so the array is "
                             f"empty: {_spread([q.size for q in every], chosen)}")
        chosen += f" and that do not fit params.larger_than {larger[0]}x{larger[1]}"
    over = [q for q in pictures if q.size[0] > canvas[0] or q.size[1] > canvas[1]]
    if over:
        spread = _spread([q.size for q in pictures], chosen)
        if oversize is None:
            raise ValueError(f"params.canvas {canvas[0]}x{canvas[1]} is too small: {spread}; {z.url}::{over[0].name} "
                             f"is {over[0].size[0]}x{over[0].size[1]} (height x width) and nothing is cut to fit. "
                             "params.larger_than and params.oversize divide the pictures by size into arrays with "
                             "tighter canvases")
        if len(over) == len(pictures):
            raise ValueError(f"no picture fits params.canvas {canvas[0]}x{canvas[1]}, so params.oversize skips "
                             f"them all: {spread}")
        pictures = [q for q in pictures if q.size[0] <= canvas[0] and q.size[1] <= canvas[1]]
        chosen += f" and that fit params.canvas {canvas[0]}x{canvas[1]}"
    if count is not None and count != len(pictures):
        raise ValueError(f"params.count is {count}, but {len(pictures)} pictures are the ones {chosen}")
    if mode is None:
        return _Pixels(io, z, pictures, (canvas[0], canvas[1]), f"its images[] entry in {urls[1]}")
    return _Painted(_boxes(doc, pictures, mode, urls[1]), pictures, (canvas[0], canvas[1]))
