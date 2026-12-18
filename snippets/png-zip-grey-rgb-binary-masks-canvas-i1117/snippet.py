"""Binary masks kept as PNGs of differing height and width, 8 bit grey files and 8 bit RGB files mixed in one
folder of a zip, whose pictures are PNG members of another zip: one mask per z plane, 1 where the stored grey is 128
or more and 0 elsewhere, each in the centre of a canvas.

A mask saved as RGB holds its grey three times, R = G = B. It is read as that grey; a pixel whose three samples
differ makes the read raise, because such a file is a picture or an overlay and no mask. A mask drawn with soft
edges holds a few greys between 0 and 255 along its outlines, which are not classes: the threshold gives the two
values the mask was drawn with. A file where more than 1 pixel in 100 is neither 0 nor 255 is no binary mask, and
its read raises.

An array has one shape, so every plane is `params.canvas` (height, width). A mask sits in the centre of its plane,
at row (height - h) // 2 and column (width - w) // 2, with 0 around it: where `tiff-png-zip-canvas-mask-values-i721`
puts a picture of the same size on the same canvas. Nothing is cropped or resampled.

The planes are the pictures (`params.images` in the zips of `params.images_urls`) in the order that snippet gives
them without a `key`: by base name without extension, digit runs comparing as numbers. Plane k is the mask whose
base name, extension left off, is that of picture k. `open_array` reads the directory of both zips and the PNG header
of every mask, nothing decoded, and raises unless every mask has a picture and every picture a mask. `read` inflates
and decodes the masks of the planes it is asked for, none for a region that lies beside the mask, and checks each
against the header of its picture, a mask of another height or width raising.
"""
import re
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
GREY, RGB = "8 bit grey", "8 bit RGB"       # the two layouts read, as a file's header names them
THRESHOLD = 128             # a pixel is 1 where the stored grey is at least this
MAX_SOFT = 0.01             # a file with a larger share of pixels that are neither 0 nor 255 is no binary mask
HELD = 32 << 20             # a zip up to this size is read once and held: io reads a 1 MiB block per small read
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
SHOWN = 5                   # names an error quotes of each kind


class _Zip:
    """One zip and its members: read by range, or from a staged file where ranges will not do."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            fh: BinaryIO = io.open(url)         # a plain URL or a stored member of an outer zip
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            fh = open(io.fetch(url), "rb")
        size = fh.seek(0, 2)
        fh.seek(0)
        if size <= HELD:                        # a zip of masks is small: its headers lie in a few blocks
            fh = BytesIO(fh.read())
        try:
            self.zf = ZipFile(fh)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the masks, and params.glob "
                             "the masks inside it") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]


class _File:
    """One PNG member: its zip, its member, the name errors call it by, and its size once its header was read."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.h = self.w = 0
        self.layout = ""

    def header(self) -> None:
        """Height, width and layout from the 29 bytes the PNG starts with; a member that is no PNG raises."""
        with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
            head = member.read(PNG_HEAD)
        if head[:8] != PNG or len(head) < PNG_HEAD or head[12:16] != b"IHDR":
            raise ValueError(f"{self.name} is not a PNG: its first bytes are {head[:8]!r}")
        self.w, self.h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        bits, colour = head[24], head[25]
        self.layout = f"{bits} bit {PNG_COLOURS.get(colour, f'colour type {colour}')}"


def _natural(stem: str) -> list[tuple[int, int | str]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text:
    the order of tiff-png-zip-canvas-mask-values-i721 for its default key."""
    return [(0, int(t)) if t.isdecimal() else (1, t) for t in re.split(r"(\d+)", stem) if t]


def _some(names: list[str], limit: int = SHOWN) -> str:
    return ", ".join(names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _offer(zips: list[_Zip]) -> str:
    """What the zips hold, as file counts by folder and extension: an error's reader chooses a pattern from it."""
    said = []
    for z in zips:
        counts: dict[str, dict[str, int]] = {}
        for info in z.infos:
            folder, _, base = info.filename.rpartition("/")
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
            by_ext[ext] = by_ext.get(ext, 0) + 1
        lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
                 for folder, by_ext in sorted(counts.items())]
        said.append(f"{z.url} holds {len(z.infos)} files: " + "; ".join(lines[:LISTED])
                    + (f"; ... ({len(lines)} folders in all)" if len(lines) > LISTED else ""))
    return ". ".join(said)


def _keyed(zips: list[_Zip], glob: str, param: str) -> dict[str, _File]:
    """The files a pattern chooses in the zips, by base name without extension, in the zips' order and in member
    name order within each; no match and two files of one base name raise."""
    by_stem: dict[str, _File] = {}
    for z in zips:
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches params.{param} {glob!r}. {_offer([z])}")
        for info in matched:
            base = info.filename.rpartition("/")[2]
            stem = base.rpartition(".")[0] or base
            if stem in by_stem:
                raise ValueError(f"{by_stem[stem].name} and {z.url}::{info.filename} have the same base name "
                                 f"{stem!r} once the extension is left off, and params.{param} {glob!r} chooses "
                                 "both; a mask is found for its picture by that name, so the pattern must choose "
                                 "one folder's files")
            by_stem[stem] = _File(z, info)
    return by_stem


def _sizes(files: list[_File], canvas: object) -> str:
    """What a canvas has to hold: the masks' sizes, and the smallest canvas that holds them all."""
    hs, ws = [f.h for f in files], [f.w for f in files]
    fits = [(s, sum(f.h <= s and f.w <= s for f in files)) for s in SQUARES]
    steps = [f"{n} fit {s}x{s}" for (s, n), (_, before) in zip(fits, [(0, 0)] + fits) if n > before]
    tall, wide = max(files, key=lambda f: f.h), max(files, key=lambda f: f.w)
    return (f"the {len(files)} masks are {min(hs)} to {max(hs)} pixels high and {min(ws)} to {max(ws)} wide "
            f"({', '.join(steps)}; the tallest is {tall.info.filename}, {tall.h}x{tall.w}, the widest "
            f"{wide.info.filename}, {wide.h}x{wide.w}, height x width). params.canvas is [height, width] of every "
            f"plane, the canvas the raw array is bound with, got {canvas!r}; the smallest canvas that holds them "
            f"all is canvas: [{max(hs)}, {max(ws)}]")


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Masks:
    axes = "zyx"                # z is there for one mask too
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that mask
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, masks: list[_File], pictures: list[_File], canvas: tuple[int, int]):
        self._masks, self._pictures, self._canvas = masks, pictures, canvas     # one of each per z plane
        self.shape = (len(masks), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last mask decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (axis.ravel() for axis in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            file, (H, W) = self._masks[k], self._canvas
            top, left = (H - file.h) // 2, (W - file.w) // 2
            # the rows and columns asked for that lie in the mask: one run of the region, as it is a slice
            inside_y = np.flatnonzero((rows >= top) & (rows < top + file.h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + file.w))
            if not (inside_y.size and inside_x.size):
                continue                    # the region lies beside the mask: nothing is read
            block = self._mask(k)[_run(rows[inside_y] - top)][:, _run(cols[inside_x] - left)]
            out[i, inside_y[0]:inside_y[-1] + 1, inside_x[0]:inside_x[-1] + 1] = block
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _mask(self, k: int) -> np.ndarray:
        """Mask k decoded whole and checked: (h, w) uint8 of 0 and 1."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file, picture = self._masks[k], self._pictures[k]
        if not picture.layout:
            picture.header()                # 29 bytes of the picture, in the block the raw array reads it from
        if (picture.h, picture.w) != (file.h, file.w):
            raise ValueError(f"{file.name} is {file.h}x{file.w} (height x width) and its picture {picture.name} is "
                             f"{picture.h}x{picture.w}: each would sit in the centre of its plane by itself, and "
                             "the files do not say how a mask of another size lies on its picture")
        img = np.asarray(imagecodecs.png_decode(file.zip.zf.read(file.info)))   # zipfile checks the member's CRC
        # a file that names a transparent colour (tRNS) decodes with one sample more than its header says
        if img.dtype != np.uint8 or img.shape != ((file.h, file.w) if file.layout == GREY else (file.h, file.w, 3)):
            raise ValueError(f"{file.name}: a PNG of {file.layout}, {file.h}x{file.w} by its header, decoded as "
                             f"{img.dtype} {img.shape}; a PNG with a transparent colour is not read")
        grey = img
        if img.ndim == 3:
            grey = img[:, :, 0]
            differ = (grey != img[:, :, 1]) | (grey != img[:, :, 2])
            if differ.any():
                y, x = (int(v) for v in np.argwhere(differ)[0])
                raise ValueError(
                    f"{file.name}: {int(differ.sum())} of the file's {differ.size} pixels ({differ.mean():.2%}) have "
                    f"R, G, B that differ, the first at row {y}, column {x}: {tuple(int(v) for v in img[y, x])}. "
                    "An RGB file is read as a mask where its three samples are equal on every pixel; this one is "
                    "a picture or an overlay, so choose the masks apart from it with params.glob")
        counts = np.bincount(grey.ravel(), minlength=256)
        soft = grey.size - int(counts[0]) - int(counts[255])
        if soft > MAX_SOFT * grey.size:
            held = [f"{v} ({int(counts[v])} pixels)" for v in np.flatnonzero(counts)]
            raise ValueError(
                f"{file.name}: {soft} of the file's {grey.size} pixels ({soft / grey.size:.2%}) are neither 0 nor "
                f"255; it stores {_some(held, 12)}. A binary mask holds 0 and 255 and at most {MAX_SOFT:.0%} of "
                f"greys between them, along soft edges, which are read as 1 from {THRESHOLD} up; this file is a "
                "picture, a mask of several classes or a probability map, which this snippet does not read")
        mask = (grey >= THRESHOLD).astype(np.uint8)
        self._last = (k, mask)
        return mask


def _zip_urls(urls: object, what: str, io: IO) -> list[str]:
    """The zips a list of urls names, an outer `<zip>::<glob>` over inner zips expanded."""
    if not isinstance(urls, (list, tuple)) or not urls or not all(isinstance(u, str) and u for u in urls):
        raise ValueError(f"{what} must be a list of urls, each naming a zip, got {urls!r}")
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{what}: {url} names more than a zip (at most one '::'); the pattern for the files "
                             "inside it goes in params.glob (the masks) or params.images (the pictures)")
    found = [u for url in urls for u in io.expand(url)]
    if len(set(found)) != len(found):
        raise ValueError(f"{what} (after glob expansion) name the same zip twice")
    return found


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, images, images_urls, canvas = (p.get(k) for k in ("glob", "images", "images_urls", "canvas"))
    urls = _zip_urls(src.urls, "the urls", io)
    theirs = urls if images_urls is None else _zip_urls(images_urls, "params.images_urls", io)
    zips = {url: _Zip(url, io) for url in urls}
    for url in theirs:
        if url not in zips:
            zips[url] = _Zip(url, io)
    mask_zips, picture_zips = [zips[u] for u in urls], [zips[u] for u in theirs]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern that chooses the masks, such as 'masks/*.png', "
                         f"got {glob!r}. {_offer(mask_zips)}")
    if not isinstance(images, str) or not images:
        raise ValueError(f"params.images must be a member name pattern that chooses the pictures the masks were "
                         f"drawn on, the glob the raw array is bound with, such as 'images/*.png', got {images!r}. "
                         f"{_offer(picture_zips)}")
    masks, pictures = _keyed(mask_zips, glob, "glob"), _keyed(picture_zips, images, "images")
    lone = [f.info.filename for stem, f in masks.items() if stem not in pictures]
    bare = [f.info.filename for stem, f in pictures.items() if stem not in masks]
    if lone or bare:
        raise ValueError(
            f"params.glob {glob!r} chooses {len(masks)} masks and params.images {images!r} {len(pictures)} "
            f"pictures, and their base names (extension left off) differ: {len(lone)} masks have no picture"
            + (f" ({_some(lone)})" if lone else "") + f", {len(bare)} pictures have no mask"
            + (f" ({_some(bare)})" if bare else "") + ". Plane k is the mask of picture k, so both patterns must "
            "choose the same images: bind the raw array with a pattern that leaves out the pictures without a mask, "
            "and give it here as params.images")
    order = sorted(pictures, key=_natural)      # stable, over the pictures as the raw array's snippet lists them
    files, partners = [masks[stem] for stem in order], [pictures[stem] for stem in order]
    # every mask's header, in the order the masks lie in their zip: a range-read zip is then read front to back
    for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset)):
        f.header()
    kinds: dict[str, list[str]] = {}
    for f in files:
        kinds.setdefault(f.layout, []).append(f.info.filename)
    if set(kinds) - {GREY, RGB}:
        raise ValueError(f"the {len(files)} masks params.glob {glob!r} chooses are "
                         + "; ".join(f"{len(names)} of {layout} (the first: {names[0]})"
                                     for layout, names in sorted(kinds.items()))
                         + ". This snippet reads masks of 8 bit grey and of 8 bit RGB with R = G = B, mixed in one "
                         "array; a palette's indices, an alpha sample and 16 bit greys it does not read")
    if not (isinstance(canvas, list) and len(canvas) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in canvas)):
        raise ValueError(_sizes(files, canvas))
    large = [f.info.filename for f in files if f.h > canvas[0] or f.w > canvas[1]]
    if large:
        raise ValueError(f"{len(large)} masks are larger than params.canvas {canvas[0]}x{canvas[1]} "
                         f"({_some(large)}), and nothing is cropped: {_sizes(files, canvas)}")
    return _Masks(files, partners, (canvas[0], canvas[1]))
