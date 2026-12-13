"""PNG images of one zip, each with a JSON of its name that states the image's size and its boxes
(`{"filename", "size": {"width", "height"}, "objects": [{"label", "bbox": [xmin, ymin, xmax, ymax], "area"}]}`):
one image per z plane, or, with `params.ids`, the boxes of its JSON painted on the same plane.

The one url names the zip. `params.glob` and `params.annotations` are member patterns that must match the same
file names (without folder and extension). An array has one shape and this snippet adds no pixels, so an array
holds the images of ONE size: `params.size` chooses it among the sizes the JSONs state, and the sorted names of
the images of that size are the z planes. An array of images and an array of boxes that are given the same
`glob`, `annotations` and `size` hold the same file in the same plane.

`open_array` reads the zip's directory, every matched JSON (they are small; members that lie together in the zip
are read in one request) and, for images, the PNG header of the array's first image. It reads no other PNG:
`read` fetches and decodes the image of the plane it is asked for, and an image whose height and width are not
what its JSON states raises there.
"""
import json
import math
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ID_MODES = ("semantic", "instance")
GLOB_CHARS = "*?["
SHOWN = 40                  # folders, names, sizes or labels listed in an error before it is cut
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
SLACK = 64                  # allowed for a local header's extra field beyond the directory's copy of it
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes (a longer member is a request of its own)
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types

# label; the columns [x0, x1) and rows [y0, y1) the box covers, cut to the image; its area as the corners give it
Box = tuple[str, int, int, int, int, float]
# of one JSON: (height, width) from `size`, the file name it gives for its image (or None), its boxes in file order
Annotation = tuple[tuple[int, int], str | None, list[Box]]


def _open_zip(url: str, io: IO) -> BinaryIO:
    """The zip at `url` as a seekable file: read by range when it can be (in the 1 MiB blocks `io` keeps), else
    staged whole (a deflated inner zip, a server without Range)."""
    try:
        return io.open(url)
    except NeedsFetch:
        return open(io.fetch(url), "rb")


def _span(info: ZipInfo, data: int) -> int:
    """Bytes from a member's local header to the end of the first `data` bytes of its (compressed) data, with
    SLACK for a local extra field longer than the directory's."""
    return 30 + len(info.filename.encode()) + len(info.extra) + SLACK + min(data, info.compress_size)


def _unpack(at: Callable[[int, int], bytes], info: ZipInfo, name: str, head: int | None) -> bytes:
    """A member's bytes, inflated if need be: all of them, checked against the directory's size and CRC, or the
    first `head` of them. `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    stored = at(info.header_offset + 30 + name_len + extra_len,
                info.compress_size if head is None else min(INFLATE, info.compress_size))
    want = info.file_size if head is None else min(head, info.file_size)
    data = stored[:want] if info.compress_type == ZIP_STORED else zlib.decompressobj(-15).decompress(stored, want)
    if head is None and (len(data) != info.file_size or zlib.crc32(data) != info.CRC):
        raise ValueError(f"{name}: the member's bytes do not have the size and CRC-32 the zip's directory gives")
    return data


def _members(f: BinaryIO, infos: list[ZipInfo], url: str, head: int | None = None) -> list[bytes]:
    """The bytes of each member (`_unpack`), in the order of `infos`. Members that lie close together in the zip
    are read in one piece: io reads in 1 MiB blocks whatever is asked and counts a request per run of blocks, so
    a folder of small files costs a few requests and one long member costs one."""
    need = INFLATE if head is not None else 1 << 62
    done: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + _span(order[k], need), k + 1
        while (j < len(order) and order[j].header_offset - end < GAP
               and order[j].header_offset + _span(order[j], need) - start <= RUN):
            end, j = max(end, order[j].header_offset + _span(order[j], need)), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            done[id(info)] = _unpack(at, info, f"{url}::{info.filename}", head)
        k = j
    return [done[id(i)] for i in infos]


def _stem(name: str) -> str:
    """A member's file name without its folder and extension: `a/images/image_00001.png` and
    `a/annotations/image_00001.json` both give image_00001."""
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


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _whole(value: object) -> bool:
    return _number(value) and float(value).is_integer() and value > 0


def _annotation(data: bytes, name: str) -> Annotation:
    """One JSON: its image's (height, width), the image file name it gives, and its boxes in file order.

    `bbox` is [xmin, ymin, xmax, ymax], the corners of a rectangle in image coordinates where pixel (row y,
    column x) is the square [x, x + 1) x [y, y + 1). The box covers the pixels whose centre lies in
    [xmin, xmax) x [ymin, ymax): for corners that are whole numbers, columns xmin .. xmax - 1 and rows
    ymin .. ymax - 1. A box is cut to the image; one that keeps no pixel raises."""
    try:
        doc = json.loads(data)
    except ValueError as e:     # JSONDecodeError and UnicodeDecodeError
        raise ValueError(f"{name}: not a JSON file ({e})") from None
    form = ("this snippet reads a JSON object with `size` ({width, height} of the image) and `objects` (a list "
            "of {label, bbox: [xmin, ymin, xmax, ymax]})")
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: a JSON {type(doc).__name__}; {form}")
    size, objects, filename = doc.get("size"), doc.get("objects"), doc.get("filename")
    if (not isinstance(size, dict) or not _whole(size.get("height")) or not _whole(size.get("width"))
            or not isinstance(objects, list) or not (filename is None or isinstance(filename, str))):
        raise ValueError(f"{name}: {form}; this file has the keys {_cut(sorted(map(str, doc)))}"
                         + (f" and `size` {str(size)[:80]}" if "size" in doc else ""))
    ny, nx = int(size["height"]), int(size["width"])
    boxes: list[Box] = []
    for n, obj in enumerate(objects, 1):
        label, bbox = (obj.get("label"), obj.get("bbox")) if isinstance(obj, dict) else (None, None)
        if not isinstance(label, str) or not label:
            raise ValueError(f"{name}: object {n} has no `label` text: {str(obj)[:120]}")
        if not (isinstance(bbox, list) and len(bbox) == 4 and all(_number(v) for v in bbox)):
            raise ValueError(f"{name}: object {n} ({label!r}) has no `bbox` of four numbers [xmin, ymin, xmax, "
                             f"ymax]: {str(bbox)[:120]}")
        xmin, ymin, xmax, ymax = bbox
        x0, y0 = max(math.ceil(xmin - 0.5), 0), max(math.ceil(ymin - 0.5), 0)
        x1, y1 = min(math.ceil(xmax - 0.5), nx), min(math.ceil(ymax - 0.5), ny)
        if x0 >= x1 or y0 >= y1:
            raise ValueError(f"{name}: object {n} ({label!r}, bbox {bbox}) is empty or lies outside the "
                             f"{ny}x{nx} (height x width) image; bbox is read as [xmin, ymin, xmax, ymax]")
        boxes.append((label, x0, y0, x1, y1, (xmax - xmin) * (ymax - ymin)))
    return (ny, nx), filename, boxes


def _ihdr(head: bytes, name: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the start of a PNG; 8 and 16 bit grey and RGB are read."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r})")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind not in (0, 2) or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth} bit {KINDS.get(kind, f'colour type {kind}')} PNG; this snippet reads 8 "
                         "and 16 bit grey and RGB PNGs")
    return height, width, depth, kind


class _Stack:
    """One file per z plane, every plane of the array's one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # the JSONs give none, and a PNG's pHYs is not read as one

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self) -> None:
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built: its patches and c planes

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
    """The PNGs: (Y, X) per plane for grey files, (3, Y, X) for RGB ones (c = R, G, B)."""

    def __init__(self, f: BinaryIO, url: str, infos: list[ZipInfo], size: tuple[int, int]):
        super().__init__()
        self._f, self._url, self._infos, self._size = f, url, infos, size
        head = _members(f, infos[:1], url, HEAD)[0]         # the first image's header: one block of the zip
        ny, nx, depth, self._kind = _ihdr(head, self._name(0))
        self.dtype = np.dtype("uint8" if depth == 8 else "uint16")
        self._check(0, (ny, nx))
        self.axes = "zcyx" if self._kind == 2 else "zyx"
        self.shape = (len(infos), *((3,) if self._kind == 2 else ()), *size)

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._infos[k].filename}"

    def _check(self, k: int, found: tuple[int, int]) -> None:
        if found != self._size:
            raise ValueError(f"{self._name(k)}: the PNG is {found[0]}x{found[1]} (height x width) but the `size` "
                             f"of its JSON says {self._size[0]}x{self._size[1]}; the planes are chosen and the "
                             "boxes are placed by `size`, so the two must agree")

    def _build(self, k: int) -> np.ndarray:
        data = _members(self._f, [self._infos[k]], self._url)[0]
        if data[:8] != PNG:
            raise ValueError(f"{self._name(k)} is not a PNG (starts {data[:8]!r})")
        img = np.asarray(imagecodecs.png_decode(data))
        kind = {2: "grey", 3: "RGB" if img.shape[-1] == 3 else f"{img.shape[-1]}-sample"}.get(img.ndim, "unreadable")
        if kind != KINDS[self._kind] or img.dtype != self.dtype:
            raise ValueError(f"{self._name(k)}: a {img.dtype} {kind} PNG, but the first image of the array is "
                             f"{self.dtype} {KINDS[self._kind]}; all files of one array must agree (a PNG with a "
                             "transparent colour decodes with an alpha sample)")
        self._check(k, (img.shape[0], img.shape[1]))
        return img if img.ndim == 2 else np.ascontiguousarray(np.moveaxis(img, 2, 0))


class _Boxes(_Stack):
    """The boxes of each JSON painted on its plane: uint16, 0 where no box is."""

    def __init__(self, boxes: list[list[Box]], size: tuple[int, int], mode: str, classes: list[str]):
        super().__init__()
        self._boxes, self._mode = boxes, mode
        self._ids = {label: i + 1 for i, label in enumerate(classes)}
        self.axes = "zyx"
        self.shape = (len(boxes), *size)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        """Boxes painted largest first (by the area their corners give, before the cut to the image), so the
        smaller of two overlapping boxes is on top; file order breaks ties, the later box on top. semantic:
        1-based index of the object's label in `classes`; instance: 1-based object number in the file."""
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


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    size, count, mode, classes = params.get("size"), params.get("count"), params.get("ids"), params.get("classes")
    if len(src.urls) != 1 or any(ch in (_member(src.urls[0]) or "") for ch in GLOB_CHARS):
        raise ValueError(f"the binding gives one url, the zip that holds the images and their JSONs (got "
                         f"{list(src.urls)}); the member patterns go in params.glob and params.annotations")
    if size is not None and not _pair(size):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if mode is not None and mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES} (the array is then the boxes; leave it out for "
                         f"the images), got {mode!r}")
    if mode != "semantic" and classes is not None:
        raise ValueError("params.classes goes with ids: semantic (the class id of a box is its label's place in "
                         f"the list); got ids {mode!r}. Drop classes, or set ids to 'semantic'")
    url = src.urls[0]
    f = _open_zip(url, io)
    by_name = {i.filename: i for i in ZipFile(f).infolist() if not i.is_dir()}
    names = list(by_name)
    images = _pick(names, params.get("glob"), "glob", "the PNG images, e.g. 'folder/images/*.png'", url)
    jsons = _pick(names, params.get("annotations"), "annotations",
                  "the JSONs, one per image and named like it, e.g. 'folder/annotations/*.json'", url)
    lone_images, lone_jsons = sorted(set(images) - set(jsons)), sorted(set(jsons) - set(images))
    if lone_images or lone_jsons:
        raise ValueError(f"{url}: params.glob and params.annotations do not hold the same file names: "
                         f"{len(lone_images)} of {len(images)} images have no JSON ({_cut(lone_images) or 'none'}) "
                         f"and {len(lone_jsons)} of {len(jsons)} JSONs have no image ({_cut(lone_jsons) or 'none'}). "
                         "A plane is an image and the JSON of its name, so both patterns must match the same "
                         f"names. The zip holds: {_offers(names)}")
    stems = sorted(images)
    parsed: dict[str, Annotation] = {}
    for stem, data in zip(stems, _members(f, [by_name[jsons[stem]] for stem in stems], url)):
        parsed[stem] = _annotation(data, f"{url}::{jsons[stem]}")
        named = parsed[stem][1]
        if named is not None and named.rpartition("/")[2] != images[stem].rpartition("/")[2]:
            raise ValueError(f"{url}::{jsons[stem]}: its `filename` is {named!r}, but the image of its name that "
                             f"params.glob matches is {images[stem]}; a JSON is paired with its image by file name")

    sizes = Counter(parsed[stem][0] for stem in stems)
    offer = (f"the JSONs state these image sizes (height x width, with the number of images): "
             f"{_cut([f'{ny}x{nx} ({n})' for (ny, nx), n in sizes.most_common()])}")
    if size is None and len(sizes) > 1:
        raise ValueError("params.size is required, as the images differ in size: [height, width] of the images "
                         f"this array holds; {offer}. One array holds the images of one size, so bind one raw "
                         "(and its label) per size")
    chosen = tuple(size) if size is not None else next(iter(sizes))
    if chosen not in sizes:
        raise ValueError(f"params.size {size} (height, width) is the size of no image; {offer}")
    stems = [stem for stem in stems if parsed[stem][0] == chosen]
    if count is not None and count != len(stems):
        raise ValueError(f"params.count is {count}, but {len(stems)} of the {len(parsed)} images that "
                         f"params.glob matches are {chosen[0]}x{chosen[1]} (height x width); {offer}")

    if mode is None:
        return _Images(f, url, [by_name[images[stem]] for stem in stems], chosen)
    boxes = [parsed[stem][2] for stem in stems]
    used = Counter(label for file in boxes for label, *_ in file)
    every = Counter(label for _, _, file in parsed.values() for label, *_ in file)
    offer = (f"The JSONs of the {len(stems)} images of {chosen[0]}x{chosen[1]} use, with their object counts: "
             f"{_cut([f'{label!r} ({n})' for label, n in sorted(used.items())]) or 'no label (they hold no object)'}"
             f"; those of all {len(parsed)} images that params.annotations matches: "
             f"{_cut([f'{label!r} ({n})' for label, n in sorted(every.items())]) or 'no label'}")
    if mode == "semantic":
        if not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                and all(isinstance(c, str) and c for c in classes)):
            raise ValueError("params.classes is required with ids: semantic: the labels in class id order, a list "
                             f"of distinct names that holds every label this array's JSONs use, got {classes!r}. "
                             f"{offer}")
        unknown = sorted(label for label in used if label not in classes)
        if unknown:
            raise ValueError(f"params.classes {classes} lacks {unknown}, which the JSONs use. {offer}")
    most = max(len(file) for file in boxes)
    if most > 65535:
        raise ValueError(f"{url}: a JSON with {most} objects exceeds uint16 ids")
    return _Boxes(boxes, chosen, mode, classes or [])
