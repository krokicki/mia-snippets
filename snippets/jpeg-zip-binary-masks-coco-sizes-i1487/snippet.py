"""Binary masks kept as grey JPEGs, one per image and named after it, members of one zip, for images of differing
height and width that an MS COCO JSON lists (`images[]` with file_name, width, height): the masks of the images
of one size as one array, one mask per z plane, 1 where the stored grey is 128 or more and 0 elsewhere. With
`params.array` 'image' the array is those images themselves, colour JPEGs in a zip of their own, one image per
z plane in the planes of their masks.

The first url is the zip of the masks. The COCO file is the second url, or `params.coco` when it is not a file
of the record (a binding's urls are on the record's hosts); the images' zip is never a url: `params.images` is
`<zip url>::<pattern>`. Both are read through `io`, like a url. `params.masks` is a mask's member name with `*`
where the image's file name without its extension stands ('Masks/*_mask.jpg': the mask of `0033.jpg` is
`Masks/0033_mask.jpg`). Every image of the COCO file must have a mask and every member that fits the pattern an
image, or open raises and names them. The planes are the images of `params.size` ([height, width]) in the
natural order of their file names, for the masks and for the images alike, so a label and a raw bound with the
same urls, `coco`, `masks` and `size` pair plane by plane. It is the plane order of
`jpeg-coco-boxes-zip-sizes-i486`, and the images are read as that snippet reads them.

`open_array` reads the zips' directories and the JSON and no JPEG; `read` fetches the mask or the image of each
plane it is asked for, one zip member at a time, and refuses one whose height and width are not what the COCO
file says of the image.
"""
import json
import re
from collections import Counter
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple
from zipfile import BadZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ARRAYS = ("mask", "image")
THRESHOLD = 128     # a pixel is 1 where the stored grey is at least this
GLOB_CHARS = "*?["
SHOWN = 30          # patterns or sizes listed in an error before it is cut
PAIRS = 8           # images without a mask, and masks without an image, named in an error
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Mask(NamedTuple):
    """One plane: a mask in the zip and what the COCO file says of its image."""
    url: str                    # <zip url>::<member>: the mask, or for an array of images the image
    image: str                  # the image's images[].file_name, without folders
    size: tuple[int, int]       # images[].height, images[].width


def _split(url: str) -> tuple[str, str | None]:
    """(file url, zip member or None), as the harness splits a url: at the first `::` of its path."""
    path = url.find("/", url.find("://") + 3)
    at = url.find("::", path) if path >= 0 else -1
    return (url, None) if at < 0 else (url[:at], url[at + 2:])


def _members(url: str, io: IO) -> list[str]:
    """The zip's member names: its directory by range, or from the zip staged whole where the server gives no
    range."""
    try:
        return io.list(url)
    except NeedsFetch:
        io.fetch(url)
        return io.list(url)


def _file(url: str, io: IO) -> Path:
    """The whole file or zip member at `url`, staged. A member is one request for its own bytes; where the
    server gives no range, its zip is staged whole once and the member taken from there."""
    try:
        return io.fetch(url)
    except NeedsFetch:
        container, member = _split(url)
        if member is None:
            raise
        io.fetch(container)
        return io.fetch(url)


def _base(name: str) -> str:
    return name.rpartition("/")[2]


def _stem(base: str) -> str:
    """A file name without its extension ('Taenia spp. egg_0110.jpg' -> 'Taenia spp. egg_0110')."""
    return base.rpartition(".")[0] if "." in base[1:] else base


def _natural(name: str) -> tuple[list[tuple[int, int | str]], str]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text.
    It is the key of jpeg-coco-boxes-zip-sizes-i486, so the two readers put one image in one plane."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", name) if t], name


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items) - shown} more)" if len(items) > shown else "")


def _offers(names: list[str], tails: bool = True) -> str:
    """What the zip holds, as patterns a binding can use for params.masks: one per folder and extension, with
    its file count. The ending that the names of a folder share from a separator on ('_mask') is kept in the
    pattern, so that `*` is what is left of a name: the image's. Without `tails` the pattern is the folder and
    the extension alone, for params.images."""
    groups: dict[tuple[str, str], list[str]] = {}
    for name in names:
        folder, slash, base = name.rpartition("/")
        stem = _stem(base)
        groups.setdefault((folder + slash, base[len(stem):]), []).append(stem)
    out = []
    for (folder, ext), stems in sorted(groups.items()):
        tail = ""
        if tails and len(stems) > 1:
            first, last = min(s[::-1] for s in stems), max(s[::-1] for s in stems)
            same = next((i for i, (a, b) in enumerate(zip(first, last)) if a != b), min(len(first), len(last)))
            found = re.search(r"[^0-9A-Za-z].*$", first[:same][::-1])   # from the first separator: not a digit
            tail = found.group(0) if found else ""                      # that the names happen to share
        out.append(f"'{folder}*{tail}{ext}' ({len(stems)})")
    return _cut(out)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fit(names: list[str], pattern: object, url: str) -> dict[str, str]:
    """What stands for `*` -> the member, for the members that `pattern` names: those that begin with what is
    before its `*` and end with what is after it, with a file name's part (no `/`) between."""
    if (not isinstance(pattern, str) or pattern.count("*") != 1 or pattern.endswith("/")
            or any(ch in pattern for ch in GLOB_CHARS[1:])):
        raise ValueError("params.masks is required: a mask's member name with one `*` where the file name of its "
                         "image stands, without the image's extension, e.g. 'folder/*_mask.jpg' (the mask of "
                         f"'0033.jpg' is then 'folder/0033_mask.jpg'); got {pattern!r}. {url} holds: "
                         f"{_offers(names)}")
    head, tail = pattern.split("*")
    fits: dict[str, str] = {}
    for name in names:
        if name.startswith(head) and name.endswith(tail) and len(name) > len(head) + len(tail):
            middle = name[len(head):len(name) - len(tail)]
            if "/" not in middle:
                fits[middle] = name
    if not fits:
        raise ValueError(f"params.masks {pattern!r} names no member of {url}, which holds: {_offers(names)}")
    return fits


def _document(url: str, io: IO) -> dict:
    """The COCO JSON at `url` (a plain url or a zip member), parsed."""
    try:
        doc = json.loads(_file(url, io).read_bytes().decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document ({e}); the second url, or params.coco, is the COCO "
                         "JSON that lists the images of the masks") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("images"), list):
        raise ValueError(f"{url}: not a COCO JSON (an object with an `images` list); the second url, or "
                         "params.coco, is the COCO JSON that lists the images of the masks")
    return doc


def _listed(doc: dict, where: str) -> dict[str, tuple[int, int]]:
    """images[] as file name (without folders) -> (height, width)."""
    out: dict[str, tuple[int, int]] = {}
    for entry in doc["images"]:
        if not (isinstance(entry, dict) and isinstance(entry.get("file_name"), str)):
            continue                # not an image that a reader of the images could name either
        base = _base(entry["file_name"].replace("\\", "/"))
        if base in out:
            raise ValueError(f"{where}: two images[] entries have the file name {base!r}; the image's size and "
                             "mask are then not one")
        if not all(_whole(entry.get(k)) and entry[k] > 0 for k in ("height", "width")):
            raise ValueError(f"{where}: the images[] entry of {base!r} has no whole-number height and width: "
                             f"{str(entry)[:200]}")
        out[base] = (entry["height"], entry["width"])
    if not out:
        raise ValueError(f"{where}: images[] names no file (no entry has a file_name)")
    return out


def _pair(listed: dict[str, tuple[int, int]], fits: dict[str, str], pattern: str, zip_url: str,
          where: str) -> list[_Mask]:
    """Every image of the COCO file with its mask, in the natural order of the images' file names. An image
    without a mask and a mask without an image raise: the array is the label of exactly the listed images."""
    by_stem: dict[str, str] = {}
    for base in sorted(listed, key=_natural):
        if _stem(base) in by_stem:
            raise ValueError(f"{where}: the images {by_stem[_stem(base)]!r} and {base!r} differ in their "
                             "extension only, and a mask is named after its image without the extension")
        by_stem[_stem(base)] = base
    bare = [base for stem, base in by_stem.items() if stem not in fits]
    stray = sorted((name for middle, name in fits.items() if middle not in by_stem), key=_natural)
    if bare or stray:
        some = next(iter(by_stem.values()))
        raise ValueError(
            f"{where} lists {len(listed)} images and params.masks {pattern!r} names {len(fits)} members of "
            f"{zip_url}, which do not pair one to one: {len(bare)} images have no mask"
            + (f" ({_cut([repr(b) for b in bare], PAIRS)})" if bare else "")
            + f" and {len(stray)} masks have no image" + (f" ({_cut([repr(s) for s in stray], PAIRS)})" if stray else "")
            + f". The mask of an image is the member that params.masks names with the image's file name, without "
            f"its extension, in place of `*`: {pattern.replace('*', _stem(some))!r} for {some!r}. Give the "
            "COCO file that lists exactly the images of these masks, and the pattern of their names; the pattern "
            f"names e.g. {_cut([repr(n) for n in sorted(fits.values(), key=_natural)[:3]])}")
    return [_Mask(f"{zip_url}::{fits[stem]}", base, listed[base]) for stem, base in by_stem.items()]


def _images(masks: list[_Mask], spec: object, io: IO, where: str) -> list[_Mask]:
    """The planes of `masks` with the image in place of its mask: the member of the images' zip that
    params.images (`<zip url>::<fnmatch pattern>`) matches and that has the image's file name. Every image of
    the COCO file must be there and every match must be one of them, or the error names them."""
    form = ("params.images is needed by an array of images (params.array 'image'): the url of the zip that holds "
            "the images, `::`, and an fnmatch pattern over its member names for the JPEGs (`*` also crosses `/`), "
            "e.g. 'https://host/images.zip::folder/*.jpg'")
    if not isinstance(spec, str) or "://" not in spec:
        raise ValueError(f"{form}; got {spec!r}. The images are those {where} lists, e.g. "
                         f"{_cut([repr(m.image) for m in masks[:3]])}")
    zip_url, pattern = _split(spec)
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); {form}") from e
    if not pattern:
        raise ValueError(f"{form}; got {spec!r}, which has no `::<pattern>`. {zip_url} holds: "
                         f"{_offers(names, tails=False)}")
    by_base: dict[str, str] = {}
    for name in sorted(n for n in names if fnmatchcase(n, pattern)):
        if _base(name) in by_base:
            raise ValueError(f"params.images pattern {pattern!r} matches two files named {_base(name)!r} "
                             f"({by_base[_base(name)]}, {name}); the COCO file names an image by its file name, "
                             f"so one array holds one folder. {zip_url} holds: {_offers(names, tails=False)}")
        by_base[_base(name)] = name
    if not by_base:
        raise ValueError(f"params.images pattern {pattern!r} matches no member of {zip_url}, which holds: "
                         f"{_offers(names, tails=False)}")
    listed = {mask.image for mask in masks}
    absent = [mask.image for mask in masks if mask.image not in by_base]
    stray = sorted((base for base in by_base if base not in listed), key=_natural)
    if absent or stray:
        raise ValueError(
            f"{where} lists {len(masks)} images and params.images pattern {pattern!r} matches {len(by_base)} "
            f"members of {zip_url}, which are not the same files by name: {len(absent)} listed images are not "
            "matched" + (f" ({_cut([repr(b) for b in absent], PAIRS)})" if absent else "")
            + f" and {len(stray)} matched members are not listed"
            + (f" ({_cut([repr(b) for b in stray], PAIRS)})" if stray else "")
            + ". The array's planes are the listed images, each with its mask, so give the zip and the pattern "
            f"of exactly these images. {zip_url} holds: {_offers(names, tails=False)}")
    return [mask._replace(url=f"{zip_url}::{by_base[mask.image]}") for mask in masks]


def _of_size(masks: list[_Mask], size: object, where: str) -> list[_Mask]:
    """The masks of the array: those of the images of `size` ([height, width]), or all of them when the images
    have one size and none is given. Any other case raises with the sizes the COCO file states and the number of
    images of each."""
    count = Counter(mask.size for mask in masks)
    offer = (f"{where} states these [height, width] for its {len(masks)} images (with the number of images): "
             + _cut([f"[{ny}, {nx}] ({n})" for (ny, nx), n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]))
    if size is None:
        if len(count) > 1:
            raise ValueError("the masks of one array have one height and width, and the images differ: give "
                             f"params.size, and bind one array per size. {offer}")
        return masks
    if not (isinstance(size, list) and len(size) == 2 and all(_whole(v) and v > 0 for v in size)):
        raise ValueError(f"params.size must be [height, width] in pixels, got {size!r}. {offer}")
    if tuple(size) not in count:
        raise ValueError(f"params.size {size} is the size of no image. {offer}")
    return [mask for mask in masks if mask.size == tuple(size)]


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
    """One file per z plane, all of one height and width."""
    access = "plane"            # any y/x region of a plane costs its whole file
    voxel_size_nm = None        # COCO states no pixel size, and a JPEG's density is a print size

    axes: str
    shape: tuple[int, ...]

    def __init__(self, io: IO, planes: list[_Mask], where: str) -> None:
        self._io, self._planes, self._where = io, planes, where
        self.dtype = np.dtype("uint8")
        self._last: tuple[int, np.ndarray] | None = None    # the last plane decoded: boxes of one plane follow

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


class _Masks(_Stack):
    """One mask per z plane: 1 where the stored grey is THRESHOLD or more."""

    def __init__(self, io: IO, planes: list[_Mask], where: str) -> None:
        super().__init__(io, planes, where)
        self.axes = "zyx"
        self.shape = (len(planes), *planes[0].size)

    def _build(self, k: int) -> np.ndarray:
        mask = self._planes[k]
        data = _file(mask.url, self._io).read_bytes()       # the harness inflates the member and checks its CRC
        ny, nx, samples, _ = _jpeg_header(data, mask.url)
        if samples != 1:
            raise ValueError(f"{mask.url}: a JPEG of {samples} samples; this snippet reads grey (one-sample) "
                             f"masks only, as 1 where the grey is {THRESHOLD} or more")
        if (ny, nx) != mask.size:
            raise ValueError(f"{mask.url}: the mask is {ny}x{nx} (height x width) but the images[] entry of its "
                             f"image {mask.image!r} in {self._where} says {mask.size[0]}x{mask.size[1]}; a mask "
                             "that is not of its image's size does not lie on it pixel by pixel")
        grey = np.asarray(imagecodecs.jpeg_decode(data))
        if grey.dtype != np.uint8 or grey.shape != (ny, nx):
            raise ValueError(f"{mask.url}: decoded as {grey.dtype} {grey.shape}, not uint8 ({ny}, {nx})")
        return (grey >= THRESHOLD).astype(self.dtype)


class _Pixels(_Stack):
    """The images of the masks: (3, Y, X) per plane, c = R, G, B, the stored pixels as libjpeg decodes them."""

    def __init__(self, io: IO, planes: list[_Mask], where: str) -> None:
        super().__init__(io, planes, where)
        self.axes = "zcyx"
        self.shape = (len(planes), 3, *planes[0].size)

    def _build(self, k: int) -> np.ndarray:
        image = self._planes[k]
        data = _file(image.url, self._io).read_bytes()      # the harness inflates the member and checks its CRC
        ny, nx, samples, orientation = _jpeg_header(data, image.url)
        if samples != 3:
            raise ValueError(f"{image.url}: a JPEG of {samples} sample{'s' * (samples != 1)}; an array of images "
                             "is three-sample (colour) JPEGs only, as the c axis R, G, B")
        if (ny, nx) != image.size:
            raise ValueError(f"{image.url}: the JPEG is {ny}x{nx} (height x width) but its images[] entry in "
                             f"{self._where} says {image.size[0]}x{image.size[1]}; the array's shape and the "
                             "masks' planes are taken from that entry, so the two must agree")
        if orientation not in (None, 1):
            raise ValueError(f"{image.url}: Exif orientation {orientation}, so the stored pixels are turned "
                             "against the picture as a viewer shows it; this snippet cannot tell which of the two "
                             "the mask was drawn on")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.shape != (ny, nx, 3):
            raise ValueError(f"{image.url}: decoded as {img.dtype} {img.shape}, not uint8 ({ny}, {nx}, 3)")
        return np.ascontiguousarray(np.moveaxis(img, 2, 0))


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    urls = list(src.urls)
    array, coco = params.get("array", "mask"), params.get("coco")
    if array not in ARRAYS:
        raise ValueError(f"params.array must be one of {ARRAYS}: 'mask' (the default) for the masks, 'image' for "
                         f"the images they were made of, which params.images names; got {array!r}")
    if coco is not None and (not isinstance(coco, str) or "://" not in coco):
        raise ValueError("params.coco must be the url of the COCO JSON that lists the images of the masks (a plain "
                         f"url, or `<zip url>::<member>` for a file inside a zip), got {coco!r}")
    if len(urls) not in (1, 2) or (len(urls) == 2) == (coco is not None) or _split(urls[0])[1] is not None:
        raise ValueError("the binding gives the zip that holds the masks as its first url (a plain url; its "
                         "members are named by params.masks, not by a `::<glob>`) and the COCO JSON that lists "
                         "their images either as the second url or, when it is not a file of the record, as "
                         "params.coco (a plain url, or `<zip url>::<member>` for a file inside a zip), not both; "
                         f"got urls {urls} and params.coco {coco!r}")
    zip_url, where = urls[0], urls[1] if len(urls) == 2 else str(coco)
    if any(ch in (_split(where)[1] or "") for ch in GLOB_CHARS):
        raise ValueError(f"the COCO JSON is one file: a plain url or `<zip url>::<member>` with the member's whole "
                         f"name, not a glob; got {where}")
    if array == "mask" and "images" in params:
        raise ValueError("params.images belongs to an array of images (params.array 'image'); the masks are "
                         f"read without their images. This array has params.array {array!r}")
    try:
        names = [n for n in _members(zip_url, io) if not n.endswith("/")]
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not read as a zip ({e}); the first url is the zip that holds the masks") from e
    pattern = params.get("masks")
    fits = _fit(names, pattern, zip_url)
    masks = _pair(_listed(_document(where, io), where), fits, str(pattern), zip_url, where)
    if array == "image":        # paired with the images before the size is chosen: every listed image is there
        return _Pixels(io, _of_size(_images(masks, params.get("images"), io, where), params.get("size"), where), where)
    return _Masks(io, _of_size(masks, params.get("size"), where), where)
