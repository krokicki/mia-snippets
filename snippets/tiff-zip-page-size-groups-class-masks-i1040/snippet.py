"""Grey 8-bit TIFF images of one or more pages in zips, formed into arrays of files of one kind (page count, height
and width, pixel size) chosen by params; and the coarser class masks of those images, kept in another zip, on the
grid of their images.

A set of images that differ in what they hold cannot be one array, and their names need not say what they hold
(here some two-page files name both stains and some name none). So `params.glob` chooses the image files among the
members of the zips the urls name, and open reads the first image file directory (IFD) of each: its page count,
height, width and pixel size. Where the files are of several kinds, `params.pages`, `params.size` and
`params.pixel_nm` choose one kind, and an open that they do not settle raises with every kind and the number of
files of each, so that a binding leaves no kind out without having seen it. The array is zcyx uint8: one file per z
plane (ordered by member name), its pages as channels, the stored samples unchanged. A palette TIFF (photometric
PALETTE, as ImageJ writes an image shown through a lookup table) is read as its stored indices, which are the
intensities; the colour map is not applied.

With `params.masks` the array is the label of those images (zyx uint8): the same files chosen by the same params,
in the same order, each image's mask found by name (`labels/{name}_bin.tif` for `<folder>/<name>.tif`). A mask is a
grey 8-bit image, a TIFF or a PNG by its first bytes whatever its name says, of the image's size or a whole number
of times smaller (the same factor for height and width); it is put on its image's grid by repeating each mask
pixel factor x factor times (nearest neighbour, the mask's rows and columns unchanged otherwise). `params.classes`
maps the values the masks store to class ids by ranges; a mask that holds a value in no range raises when it is
read, and `classes: []` makes open decode the masks and list what they store.

No pixel is decoded at open (but with `classes: []`). `read` inflates and decodes the files of the planes it is
asked for and returns the region it is asked for.
"""
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
HEAD = 1 << 16              # bytes of a member inflated for its first IFD; one whose tags lie later is read whole
BLOCK = 1 << 20             # io keeps what it reads in blocks of this size ...
PIECE = 8 << 20             # ... and asks for the missing blocks of one read in one request of at most this size
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
LISTED = 40                 # kinds, folders or values listed in an error
NAMED = 8                   # files named in an error
# TIFF tags read from the first IFD, and the field types they have: BYTE, ASCII, SHORT, LONG, RATIONAL
WIDTH, HEIGHT, BITS, PHOTOMETRIC, DESCRIPTION, SAMPLES, XRES, YRES, FORMAT = 256, 257, 258, 262, 270, 277, 282, 283, 339
FIELD = {1: ("B", 1), 2: ("s", 1), 3: ("H", 2), 4: ("I", 4), 5: ("II", 8)}
LAYOUT = (WIDTH, HEIGHT, BITS, PHOTOMETRIC, SAMPLES, FORMAT)
PHOTOMETRICS = {0: "MINISWHITE", 1: "MINISBLACK", 2: "RGB", 3: "PALETTE"}
# ImageJ's `unit=` (its description escapes the micro sign) as nanometres
UNITS = {"micron": 1e3, "um": 1e3, "\xb5m": 1e3, "\\u00B5m": 1e3, "\\u00b5m": 1e3, "nm": 1.0, "mm": 1e6}
Kind = tuple[int, int, int, float | None]       # pages, height, width, nanometres a pixel (None: not stated)


class _Short(Exception):
    """The bytes held end before what a header names: the whole member says it."""


class _Zip:
    """One zip: its directory through `zipfile`, and the file it is read from (range reads, or a staged file)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            self._fh: BinaryIO = io.open(url)   # a plain URL or a stored member of an outer zip: read by range
            self.zf = ZipFile(self._fh)
        except NeedsFetch:                      # a deflated member of an outer zip, a server without Range
            self._fh = open(io.fetch(url), "rb")
            self.zf = ZipFile(self._fh)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names a zip that holds the images or their masks, "
                             "and params.glob the images inside") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]

    def ahead(self, spans: list[tuple[int, int]]) -> None:
        """Read the byte spans [start, end) of the zip ahead of zipfile, which reads a member a few KiB at a time:
        each of its reads that meets a block not yet held is one request to the server, so a member of 8 MiB is
        eight and the headers of 190 members are 190, on a host that limits requests (Zenodo answers most of
        them 429 and each then waits). Blocks less than 8 MiB apart are read as one run, in reads of 8 MiB (one
        request each where the blocks are not held yet): a run costs at most 7 MiB more than asking for a span
        by itself, and saves a request. A span that lies in one block far from the others is left to zipfile."""
        runs: list[list[int]] = []
        blocks = {b for start, end in spans for b in range(start // BLOCK, (max(end, start + 1) - 1) // BLOCK + 1)}
        for block in sorted(blocks):
            if runs and (block - runs[-1][1]) * BLOCK <= PIECE:
                runs[-1][1] = block
            else:
                runs.append([block, block])
        for first, last in runs:
            if last == first:
                continue
            self._fh.seek(first * BLOCK)
            left = (last - first + 1) * BLOCK
            while left > 0:
                got = self._fh.read(min(left, PIECE))
                if not got:             # the end of the zip
                    break
                left -= len(got)

    def span(self, info: ZipInfo, inflated: int | None = None) -> tuple[int, int]:
        """The bytes of the zip that hold a member's local header and its data, or the data's first `inflated`
        bytes (no more stored bytes than that, and some for the deflate blocks' own headers)."""
        stored = info.compress_size if inflated is None else min(info.compress_size, inflated + SLACK)
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + stored


class _File:
    """One member of a zip, and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self.stem = _stem(info.filename)

    def whole(self) -> bytes:
        self.zip.ahead([self.zip.span(self.info)])
        return self.zip.zf.read(self.info)          # zipfile inflates the member and checks its CRC

    def header(self, parse: Callable[[bytes, str, bool], tuple]) -> tuple:
        """What `parse` reads from the member's first bytes, or from the whole member where they do not hold it.
        Kept for the arrays opened after this one (a raw array and its labels read the same headers): a member of
        the same zip with the same name, length and CRC is the same file."""
        key = (parse.__name__, self.zip.url, self.info.filename, self.info.file_size, self.info.CRC)
        if key not in _HEADERS:
            _HEADERS[key] = self._header(parse)
        return _HEADERS[key]

    def _header(self, parse: Callable[[bytes, str, bool], tuple]) -> tuple:
        with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
            head = member.read(HEAD)
        try:
            return parse(head, self.name, len(head) >= self.info.file_size)
        except _Short:
            pass
        try:
            return parse(self.whole(), self.name, True)
        except _Short:
            raise ValueError(f"{self.name}: a TIFF cut short inside its header") from None


_HEADERS: dict[tuple, tuple] = {}


def _headers(files: list[_File], parse: Callable[[bytes, str, bool], tuple]) -> list[tuple]:
    """The header of every file, in the order given. The files are read in the order they lie in their zips, the
    bytes that hold their headers read ahead in runs."""
    by_zip: dict[str, list[_File]] = {}
    for file in files:
        by_zip.setdefault(file.zip.url, []).append(file)
    for group in by_zip.values():
        group.sort(key=lambda f: f.info.header_offset)
        group[0].zip.ahead([f.zip.span(f.info, HEAD) for f in group
                            if (parse.__name__, f.zip.url, f.info.filename, f.info.file_size, f.info.CRC)
                            not in _HEADERS])
        for file in group:
            file.header(parse)
    return [file.header(parse) for file in files]


def _stem(member: str) -> str:
    base = member.rpartition("/")[2]
    return base.rpartition(".")[0] or base


def _ifd(data: bytes, name: str, wanted: tuple[int, ...]) -> tuple[dict[int, tuple | bytes], bool]:
    """The tags `wanted` of a classic TIFF's first IFD, and whether another IFD follows it."""
    if data[:4] == b"II*\x00":
        order = "<"
    elif data[:4] == b"MM\x00*":
        order = ">"
    elif data[:4] in (b"II+\x00", b"MM\x00+"):
        raise ValueError(f"{name} is a BigTIFF; this snippet reads classic TIFF files")
    else:
        raise ValueError(f"{name} is not a TIFF: its first bytes are {data[:8]!r}")

    def take(at: int, n: int) -> bytes:
        if at + n > len(data):
            raise _Short
        return data[at:at + n]

    at = struct.unpack(order + "I", take(4, 4))[0]
    n = struct.unpack(order + "H", take(at, 2))[0]
    body = take(at + 2, 12 * n + 4)
    tags: dict[int, tuple | bytes] = {}
    for k in range(n):
        tag, kind, count = struct.unpack(order + "HHI", body[12 * k:12 * k + 8])
        if tag not in wanted or kind not in FIELD:
            continue
        code, size = FIELD[kind]
        raw = body[12 * k + 8:12 * k + 12]
        if size * count > 4:                    # the value lies elsewhere in the file
            raw = take(struct.unpack(order + "I", raw)[0], size * count)
        raw = raw[:size * count]
        tags[tag] = raw if kind == 2 else struct.unpack(order + code * count, raw)
    return tags, struct.unpack(order + "I", body[12 * n:])[0] != 0


def _grey8(tags: dict[int, tuple | bytes], name: str, photometrics: tuple[int, ...], reads: str) -> tuple[int, int]:
    """(height, width) of a page of one unsigned 8-bit sample a pixel; any other raises, saying what the file is."""
    try:
        width, height = int(tags[WIDTH][0]), int(tags[HEIGHT][0])
    except (KeyError, IndexError):
        raise ValueError(f"{name}: a TIFF whose first IFD gives no ImageWidth and ImageLength") from None
    bits, samples = tuple(tags.get(BITS, (1,))), int(tags.get(SAMPLES, (1,))[0])
    kind, photometric = int(tags.get(FORMAT, (1,))[0]), tags.get(PHOTOMETRIC, (None,))[0]
    if samples != 1 or bits != (8,) or kind != 1 or photometric not in photometrics:
        raise ValueError(f"{name}: a TIFF of {height}x{width}, {samples} samples a pixel of {list(bits)} bits, sample "
                         f"format {kind}, photometric {PHOTOMETRICS.get(photometric, photometric)}; {reads}")
    return height, width


def _image_header(data: bytes, name: str, complete: bool) -> Kind:
    """An image's page count, height, width and pixel size, from its first IFD."""
    tags, more = _ifd(data, name, LAYOUT + (DESCRIPTION, XRES, YRES))
    height, width = _grey8(tags, name, (1, 3), "this snippet reads images of one unsigned 8-bit sample a pixel, "
                           "photometric MINISBLACK or PALETTE (the stored indices are returned)")
    text = bytes(tags.get(DESCRIPTION, b"")).split(b"\x00")[0].decode("latin-1")
    imagej = None
    if text.startswith("ImageJ="):      # ImageJ's description: one key=value a line
        imagej = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    nm = None
    if imagej is not None and imagej.get("unit") in UNITS and XRES in tags and YRES in tags:
        (xn, xd), (yn, yd) = tags[XRES][:2], tags[YRES][:2]     # pixels per unit, as fractions
        if xn and xd and yn and yd:
            scale = UNITS[imagej["unit"]]
            nm, across = scale * yd / yn, scale * xd / xn
            if abs(nm - across) > 1e-6 * nm:
                raise ValueError(f"{name}: its pixels are {nm:.4f} nm high and {across:.4f} nm wide; this snippet "
                                 "reads images of square pixels")
    if imagej is not None and "images" in imagej:
        try:
            pages, channels = int(imagej["images"]), int(imagej.get("channels", 1))
        except ValueError:
            raise ValueError(f"{name}: its ImageJ description does not count its images: {text[:200]!r}") from None
        if pages < 1 or (pages > 1 and channels != pages):
            raise ValueError(f"{name}: an ImageJ stack of {pages} images of which {channels} are channels "
                             f"({text[:200]!r}); this snippet reads the pages of a file as its channels")
    elif not more:
        pages = 1
    elif not complete:
        raise _Short                    # IFDs follow the pixels: the whole file counts them
    else:
        with _tiff(data, name) as tif:
            pages = len(tif.pages)
    return pages, height, width, nm


def _mask_header(data: bytes, name: str, complete: bool) -> tuple[int, int]:
    """(height, width) of a mask: a grey PNG of 8 bits, or a TIFF of one page of one unsigned 8-bit sample."""
    if data[:8] == PNG:
        if len(data) < PNG_HEAD or data[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG without an IHDR chunk")
        if (data[24], data[25]) != (8, 0):
            raise ValueError(f"{name} is a PNG of colour type {data[25]}, {data[24]} bits a sample; a mask is a grey "
                             "PNG of 8 bits (colour type 0) or a TIFF of one grey 8-bit page")
        return int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big")
    tags, more = _ifd(data, name, LAYOUT)
    size = _grey8(tags, name, (1,), "a mask is a TIFF of one page of one unsigned 8-bit sample a pixel, photometric "
                  "MINISBLACK, or a grey PNG of 8 bits")
    if more:
        raise ValueError(f"{name} holds more than one page; a mask is a TIFF of one page or a PNG")
    return size


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _some(items: list, limit: int = LISTED, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _sel(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1 and index[-1] - index[0] == index.size - 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Images:
    """The images of one kind: zcyx, one file per z plane, its pages as channels."""
    access = "plane"            # one deflated file per z plane: any region of it costs inflating that file
    axes = "zcyx"
    dtype = np.dtype("uint8")

    def __init__(self, files: list[_File], kind: Kind):
        self._files = files
        self._pages, self._height, self._width, nm = kind
        self.shape = (len(files), self._pages, self._height, self._width)
        self.voxel_size_nm = None if nm is None else {"y": nm, "x": nm}
        self._last: tuple[int, np.ndarray] | None = None    # the last file decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, chans, rows, cols = (i.ravel() for i in index)
        out = np.empty((planes.size, chans.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            out[i] = self._stack(k)[_sel(chans)][:, _sel(rows)][:, :, _sel(cols)]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _stack(self, k: int) -> np.ndarray:
        """File k decoded: (pages, height, width), checked against what its header said at open."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        with _tiff(file.whole(), file.name) as tif:
            pages = [np.asarray(page.asarray()) for page in tif.pages]
        want = (self._height, self._width)
        if len(pages) != self._pages or any(p.shape != want or p.dtype != self.dtype for p in pages):
            got = _some([f"{p.dtype} {list(p.shape)}" for p in pages], NAMED)
            raise ValueError(f"{file.name} decodes to {len(pages)} pages ({got}), and its first IFD said {self._pages} "
                             f"pages of uint8 {list(want)}: its IFDs do not all describe one such page")
        stack = np.stack(pages)
        self._last = (k, stack)
        return stack


class _Masks:
    """The masks of the images of one kind, as class ids on the grid of their images: zyx."""
    access = "plane"
    axes = "zyx"
    dtype = np.dtype("uint8")

    def __init__(self, masks: list[_File], sizes: list[tuple[int, int]], factors: list[int], kind: Kind,
                 ids: np.ndarray, covered: np.ndarray, classes: list):
        self._masks, self._sizes, self._factors = masks, sizes, factors     # one of each per z plane
        self._ids, self._covered, self._classes = ids, covered, classes
        _, height, width, nm = kind
        self.shape = (len(masks), height, width)
        self.voxel_size_nm = None if nm is None else {"y": nm, "x": nm}     # the image's: the mask is on its grid
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.empty((planes.size, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            factor = self._factors[k]       # image pixel (y, x) lies in mask pixel (y // factor, x // factor)
            out[i] = self._classes_of(k)[_sel(rows // factor)][:, _sel(cols // factor)]
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _classes_of(self, k: int) -> np.ndarray:
        """Mask k decoded, on its own grid, as class ids; a stored value in no range of params.classes raises."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._masks[k]
        stored = _mask_pixels(file, self._sizes[k])
        counts = np.bincount(stored.ravel(), minlength=256)
        other = np.flatnonzero(counts * ~self._covered)
        if other.size:
            raise ValueError(
                f"{file.name} stores values that no range of params.classes {self._classes} holds: "
                + _some([f"{v} ({counts[v]} pixels)" for v in other.tolist()])
                + f"; it stores {int(np.count_nonzero(counts))} values in all. Give every stored value a class "
                "([low, high, id], id 0 for background); classes [] lists what the masks store")
        ids = self._ids[stored]
        self._last = (k, ids)
        return ids


def _mask_pixels(file: _File, size: tuple[int, int]) -> np.ndarray:
    """A mask decoded whole: (height, width) uint8, as its header said."""
    data = file.whole()
    if data[:8] == PNG:
        img = np.asarray(imagecodecs.png_decode(data))
    else:
        with _tiff(data, file.name) as tif:
            img = np.asarray(tif.pages[0].asarray())
    if img.shape != size or img.dtype != np.uint8:
        raise ValueError(f"{file.name} decodes to {img.dtype} {list(img.shape)}, and its header said uint8 "
                         f"{list(size)}")
    return img


def _offer(zips: list[_Zip]) -> str:
    """What the zips hold, as file counts by folder and extension: an error's reader chooses a pattern from it."""
    lines = []
    for z in zips:
        counts: dict[tuple[str, str], int] = {}
        for info in z.infos:
            folder, _, base = info.filename.rpartition("/")
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            key = (folder + "/" if folder else "(top level)", ext)
            counts[key] = counts.get(key, 0) + 1
        lines.append(f"{z.url} holds "
                     + _some([f"{n} {ext} in {folder!r}" for (folder, ext), n in sorted(counts.items())]))
    return "; ".join(lines)


def _label(kind: Kind) -> str:
    pages, height, width, nm = kind
    return f"pages {pages}, size [{height}, {width}], pixel_nm {'none' if nm is None else round(nm, 3)}"


def _choose(found: list[tuple[_File, Kind]], pages: int | None, size: list | None,
            pixel_nm: float | str | None) -> tuple[list[_File], Kind]:
    """The files of the kind the params choose, by member name, and that kind."""
    groups: dict[Kind, list[_File]] = {}
    exact: dict[Kind, set[float | None]] = {}
    for file, (n, h, w, nm) in found:
        key = (n, h, w, None if nm is None else round(nm, 3))
        groups.setdefault(key, []).append(file)
        exact.setdefault(key, set()).add(nm)
    listing = (f"the {len(found)} images params.glob chooses are of {len(groups)} kinds: "
               + _some([f"{_label(k)}: {len(groups[k])} file{'s' * (len(groups[k]) != 1)} "
                        f"(e.g. {groups[k][0].info.filename})"
                        for k in sorted(groups, key=lambda k: (-k[0], -k[1], -k[2], k[3] is None, k[3] or 0))],
                       sep="; ")
               + ". pixel_nm is the pixel size in nm that ImageJ's unit and the TIFF resolution state, 'none' "
               "where a file states none")
    want = None if isinstance(pixel_nm, str) or pixel_nm is None else round(float(pixel_nm), 3)
    fit = [k for k in groups
           if (pages is None or k[0] == pages) and (size is None or [k[1], k[2]] == size)
           and (pixel_nm in (None, "any") or (k[3] is None if pixel_nm == "none" else k[3] == want))]
    given = ", ".join(f"params.{name} {value!r}" for name, value in
                      (("pages", pages), ("size", size), ("pixel_nm", pixel_nm)) if value is not None)
    if not fit:
        raise ValueError(f"no image is of {given}; {listing}")
    if len({k[:3] for k in fit}) > 1:
        raise ValueError(
            f"an array holds the files of one kind, and {given or 'no param'} leaves {len(fit)} kinds; {listing}. "
            "Choose one with params.pages and params.size (and params.pixel_nm), the same for a raw array and its "
            "labels, and bind an array for each kind, so that no file is left out")
    if len(fit) > 1 and pixel_nm != "any":
        raise ValueError(
            f"the images of pages {fit[0][0]}, size [{fit[0][1]}, {fit[0][2]}] state {len(fit)} pixel sizes, and an "
            f"array has one; {listing}. params.pixel_nm chooses the files of one pixel size (a number as listed, or "
            "'none'), an array for each; 'any' takes them all and the array then states no voxel size")
    files = sorted((f for k in fit for f in groups[k]), key=lambda f: (f.info.filename, f.zip.url))
    sizes = set().union(*(exact[k] for k in fit))
    nm = None if len(fit) > 1 else sizes.pop() if len(sizes) == 1 else fit[0][3]    # files alike to 0.001 nm
    return files, (fit[0][0], fit[0][1], fit[0][2], nm)


def _pair(zips: list[_Zip], images: list[_File], rx: re.Pattern, template: str) -> dict[str, _File]:
    """The mask of every image, by the image's name; an image without a mask, a mask without an image, and two
    files that claim one partner raise, naming them."""
    masks: dict[str, _File] = {}
    for z in zips:
        for info in z.infos:
            m = rx.fullmatch(info.filename)
            if m is None:
                continue
            if m.group(1) in masks:
                raise ValueError(f"{masks[m.group(1)].name} and {z.url}::{info.filename} are both the mask "
                                 f"{info.filename!r}; a mask is in one of the zips")
            masks[m.group(1)] = _File(z, info)
    if not masks:
        raise ValueError(f"no member of the zips is named as params.masks {template!r} says; {_offer(zips)}")
    by_stem: dict[str, _File] = {}
    for file in images:
        if file.stem in by_stem:
            raise ValueError(f"{by_stem[file.stem].name} and {file.name} have one name, {file.stem!r}, and so one "
                             f"mask ({template.replace('{name}', file.stem)}); let params.glob choose one of them")
        by_stem[file.stem] = file
    lone = [f.info.filename for f in images if f.stem not in masks]
    if lone:
        raise ValueError(
            f"{len(lone)} of the {len(images)} images params.glob chooses have no mask: {_some(lone, NAMED)}. The "
            f"mask of <folder>/<name>.<ext> is the member {template!r}, and {len(masks)} members are named so "
            f"(e.g. {next(iter(masks.values())).info.filename}); {_offer(zips)}")
    stems = {_stem(i.filename) for z in zips for i in z.infos if rx.fullmatch(i.filename) is None}
    bare = sorted(f.info.filename for name, f in masks.items() if name not in stems)
    if bare:
        raise ValueError(
            f"{len(bare)} of the {len(masks)} masks named as params.masks {template!r} says have no image in the "
            f"zips: {_some(bare, NAMED)}. Add the zip that holds their images to the urls (its directory alone is "
            f"read); {_offer(zips)}")
    return {stem: masks[stem] for stem in by_stem}


def _survey(masks: list[_File], sizes: list[tuple[int, int]]) -> str:
    """Every mask decoded: the values they store, with the files and pixels that hold each."""
    files, pixels = np.zeros(256, np.int64), np.zeros(256, np.int64)
    first: dict[int, str] = {}
    for file, size in zip(masks, sizes):
        counts = np.bincount(_mask_pixels(file, size).ravel(), minlength=256)
        files += counts > 0
        pixels += counts
        for v in np.flatnonzero(counts).tolist():
            first.setdefault(v, file.info.filename)
    values = sorted(np.flatnonzero(pixels).tolist(), key=lambda v: (-int(pixels[v]), v))
    lines = [f"{v} in {files[v]} files, {pixels[v]} pixels" + (f" (e.g. {first[v]})" if files[v] < len(masks) else "")
             for v in values[:LISTED]]
    rest = values[LISTED:]
    if rest:
        lines.append(f"and {len(rest)} other values from {min(rest)} to {max(rest)}, each in at most "
                     f"{int(files[rest].max())} files and {int(pixels[rest].max())} pixels, "
                     f"{int(pixels[rest].sum())} pixels in all")
    return (f"the {len(masks)} masks store {len(values)} values in {int(pixels.sum())} pixels, most pixels first: "
            + "; ".join(lines))


def _whole(value: object, least: int = 0, most: int | None = None) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool) and value >= least
            and (most is None or value <= most))


def _tables(classes: list) -> tuple[np.ndarray, np.ndarray]:
    """params.classes as a lookup table from stored value to class id, and the stored values it covers."""
    ids, covered = np.zeros(256, np.uint8), np.zeros(256, bool)
    ok = all(isinstance(c, list) and len(c) == 3 and all(_whole(v, 0, 255) for v in c) and c[0] <= c[1]
             for c in classes)
    if ok:
        for low, high, class_id in classes:
            ok = ok and not covered[low:high + 1].any()
            covered[low:high + 1] = True
            ids[low:high + 1] = class_id
    if not ok or not ids.any():
        raise ValueError(
            f"params.classes must be a list of [low, high, id]: the stored values low..high (0 to 255, low <= high) "
            f"are class id (0 to 255, 0 for background), no value in two ranges and some id above 0, e.g. "
            f"[[0, 63, 0], [64, 191, 1], [192, 255, 2]]; got {classes!r}. classes [] lists what the masks store")
    return ids, covered


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, pages, size, pixel_nm, template, classes = (p.get(k) for k in
                                                      ("glob", "pages", "size", "pixel_nm", "masks", "classes"))
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images (or, for a label, their masks), and "
                         "params.glob the images inside")
    if pages is not None and not _whole(pages, 1):
        raise ValueError(f"params.pages must be a whole number of pages (channels), 1 or more, got {pages!r}")
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v, 1) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    number = isinstance(pixel_nm, (int, float)) and not isinstance(pixel_nm, bool) and pixel_nm > 0
    if pixel_nm is not None and not number and pixel_nm not in ("none", "any"):
        raise ValueError(f"params.pixel_nm must be a pixel size in nm (as the kinds are listed, to 0.001 nm), 'none' "
                         f"for the files that state none, or 'any', got {pixel_nm!r}")
    if classes is not None and not isinstance(classes, list):
        raise ValueError(f"params.classes must be a list of [low, high, id], got {classes!r}")
    if classes is not None and template is None:
        raise ValueError("params.classes is for a label array, which params.masks makes: masks says how an image's "
                         "mask is named, e.g. 'labels/{name}_bin.tif'")
    rx = None
    if template is not None:
        if not isinstance(template, str) or template.count("{name}") != 1:
            raise ValueError(f"params.masks must be the member name of an image's mask with {{name}} once, where the "
                             f"image's base name without its extension goes, e.g. 'labels/{{name}}_bin.tif'; got "
                             f"{template!r}")
        before, after = template.split("{name}")
        rx = re.compile(re.escape(before) + "([^/]+)" + re.escape(after))
    tables = _tables(classes) if classes else None      # a wrong list raises before any byte is read
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    zips = [_Zip(url, io) for url in urls]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'training/*.tif', got {glob!r}; "
                         f"{_offer(zips)}")
    # a member named as a mask is never an image, so one pattern can choose the images of every folder
    images = [_File(z, i) for z in zips for i in z.infos
              if fnmatchcase(i.filename, glob) and (rx is None or rx.fullmatch(i.filename) is None)]
    if not images:
        raise ValueError(f"params.glob {glob!r} matches no member of the zips"
                         + (" that is not a mask" if rx is not None else "") + f"; {_offer(zips)}")
    partner = _pair(zips, images, rx, template) if rx is not None else {}
    found = list(zip(images, _headers(images, _image_header)))
    files, kind = _choose(found, pages, size, pixel_nm)
    if rx is None:
        return _Images(files, kind)
    masks = [partner[f.stem] for f in files]
    sizes: list[tuple[int, int]] = _headers(masks, _mask_header)
    factors = []
    for file, mask, (h, w) in zip(files, masks, sizes):
        if kind[1] % h or kind[2] % w or kind[1] // h != kind[2] // w:
            raise ValueError(f"{mask.name} is {h}x{w} (height x width) and its image {file.name} is "
                             f"{kind[1]}x{kind[2]}: a mask is put on its image's grid only where the image is a "
                             "whole number of times the mask's size, the same for height and width")
        factors.append(kind[1] // h)
    if tables is None:
        listing = _survey(masks, sizes) if classes is not None else "classes [] lists the values the masks store"
        raise ValueError(
            f"params.classes says which stored values are which class, as [low, high, id] ranges, e.g. "
            f"[[0, 63, 0], [64, 191, 1], [192, 255, 2]]; for the {len(masks)} masks of the images of pages "
            f"{kind[0]}, size [{kind[1]}, {kind[2]}]"
            + (f", pixel_nm {pixel_nm!r}" if pixel_nm is not None else "") + f": {listing}")
    return _Masks(masks, sizes, factors, kind, tables[0], tables[1], classes)
