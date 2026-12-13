"""Single-page grey or RGB TIFF images of differing height and width, chosen by `<zip url>::<glob>` urls from the
members of one or more zips, one image per z plane; or, with `params.images`, the PNG mask of each of those images
on the same planes.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled.

`open_array` reads the start of every image the urls choose (the first image file directory of the TIFF: a
deflated member's first bytes are read from the zip by range and inflated, the member is not staged), so heights
and widths are known before any pixel is read: a missing or too small canvas raises there and states the sizes,
images larger than the canvas can be left out (`skip_larger`) and images that fit a smaller size left to another
array (`skip_fitting`). `read` stages the files of the planes it is asked for (`io.fetch`, one member each), and
none for a region that lies on the fill.

The label form takes the raw's urls with the masks' names in place of the images' (`...--msk.png` for
`...--img.tif`) and `images: [mask text, image text]`. It chooses and places its planes by the images exactly as
the raw form does, so plane k of both is the k-th image, and reads plane k from that image's mask.
"""
import math
import struct
import zlib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO
from weakref import WeakKeyDictionary
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEAD = 4096                 # bytes of a file read for its first IFD; a TIFF that has it later is staged whole at open
SPAN = HEAD + 1024          # stored bytes of a deflated member that hold its first HEAD bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
PNG = b"\x89PNG\r\n\x1a\n"
# TIFF tags read from the first IFD
WIDTH, HEIGHT, BITS, PHOTOMETRIC, DESCRIPTION, SAMPLES, XRES, YRES, FORMAT = 256, 257, 258, 262, 270, 277, 282, 283, 339
FIELD = {1: "B", 2: "s", 3: "H", 4: "I", 5: "II"}      # BYTE, ASCII, SHORT, LONG, RATIONAL: the types those tags have
PNG_KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
# nanometres in the units ImageJ writes into a TIFF's description
UNITS = {"nm": 1.0, "micron": 1e3, "um": 1e3, "\xb5m": 1e3, "μm": 1e3, "\\u00B5m": 1e3, "mm": 1e6, "cm": 1e7}

# what a TIFF is: (height, width, samples per pixel, dtype name, (y, x) pixel size in nm or None)
Layout = tuple[int, int, int, str, tuple[float, float] | None]
# the layouts measured through each io, by file: the arrays of one job (size classes, a raw and its label) name the
# same images, and each is measured once
MEASURED: WeakKeyDictionary[IO, dict[str, Layout]] = WeakKeyDictionary()


def _split(url: str) -> tuple[str, str | None]:
    """(zip url, member name or pattern); None for a url without `::` after its host."""
    i = url.find("::", max(url.find("/", url.find("://") + 3), 0))
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a zip offers a pattern, for an error message: its folders, each with its number of files and the first."""
    count: dict[str, tuple[int, str]] = {}
    for n in sorted(names):
        if not n.endswith("/"):
            folder = n.rpartition("/")[0] + "/" if "/" in n else "(top level)"
            count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n.rpartition("/")[2])
    shown = [f"{folder} ({n} files, e.g. {first})" for folder, (n, first) in sorted(count.items())]
    return "; ".join(shown[:LISTED]) + (f"; ... ({len(shown)} folders)" if len(shown) > LISTED else "")


def _members(zip_url: str, pattern: str, names: list[str]) -> list[str]:
    """The files of a zip that a url's member part names (`fnmatch` syntax, `*` also crosses `/`), sorted."""
    found = sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, pattern))
    if not found:
        raise ValueError(f"no member of {zip_url} matches {pattern!r}; the zip has {_folders(names)}")
    return found


def _pixel_nm(description: str, xres: tuple | None, yres: tuple | None) -> tuple[float, float] | None:
    """(y, x) pixel size in nm of a TIFF that ImageJ calibrated: its description names a unit of length and the
    resolution tags give pixels per unit. Any other TIFF's resolution is a print size and is not read."""
    if not description.startswith("ImageJ=") or not xres or not yres or 0 in (*xres[:2], *yres[:2]):
        return None
    unit = next((line[5:].strip() for line in description.splitlines() if line.startswith("unit=")), None)
    if unit not in UNITS:
        return None
    return yres[1] / yres[0] * UNITS[unit], xres[1] / xres[0] * UNITS[unit]


def _ifd(head: bytes) -> dict[int, tuple] | None:
    """The tags named above from the IFD of a classic TIFF with one page, as {tag: values}; None when `head`, the
    start of the file, is not such a file (BigTIFF, a second IFD) or ends before the IFD or one of those values."""
    order = {TIFF[0]: "<", TIFF[1]: ">"}.get(head[:4])
    if order is None or len(head) < 8:
        return None
    at = struct.unpack(order + "I", head[4:8])[0]
    if at + 2 > len(head):
        return None
    entries = struct.unpack(order + "H", head[at:at + 2])[0]
    end = at + 2 + 12 * entries
    if end + 4 > len(head) or struct.unpack(order + "I", head[end:end + 4])[0]:
        return None
    tags: dict[int, tuple] = {}
    for k in range(entries):
        entry = head[at + 2 + 12 * k:at + 14 + 12 * k]
        tag, kind, n = struct.unpack(order + "HHI", entry[:8])
        if tag not in (WIDTH, HEIGHT, BITS, PHOTOMETRIC, DESCRIPTION, SAMPLES, XRES, YRES, FORMAT):
            continue
        if kind not in FIELD:
            return None
        size = n * struct.calcsize(FIELD[kind])                 # all five types are whole bytes, unaligned
        start = at + 10 + 12 * k if size <= 4 else struct.unpack(order + "I", entry[8:])[0]   # inline, or an offset
        if start + size > len(head):
            return None
        code = f"{n}s" if kind == 2 else f"{n * len(FIELD[kind])}{FIELD[kind][0]}"
        tags[tag] = struct.unpack(order + code, head[start:start + size])
    return tags


def _from_head(head: bytes) -> Layout | None:
    """A file's layout from its first bytes alone, for a single-page 8 or 16 bit grey or RGB TIFF whose IFD lies in
    them; None for any other file, which is then staged whole and read by tifffile, which says what it is."""
    tags = _ifd(head)
    if tags is None or not {WIDTH, HEIGHT} <= set(tags):
        return None
    samples, bits = tags.get(SAMPLES, (1,))[0], set(tags.get(BITS, (1,)))
    if (samples, tags.get(PHOTOMETRIC, (None,))[0]) not in ((1, 1), (3, 2)) or bits not in ({8}, {16}) \
            or set(tags.get(FORMAT, (1,))) != {1}:
        return None
    description = tags.get(DESCRIPTION, (b"",))[0].split(b"\x00")[0].decode("latin-1")
    if any(line.startswith("images=") and line != "images=1" for line in description.splitlines()):
        return None             # an ImageJ stack
    return tags[HEIGHT][0], tags[WIDTH][0], samples, f"uint{bits.pop()}", \
        _pixel_nm(description, tags.get(XRES), tags.get(YRES))


def _from_tif(tif: tifffile.TiffFile, name: str) -> Layout:
    """A staged file's layout as tifffile reads it. Raises for a file this snippet does not read, saying what it
    is."""
    page = tif.pages[0]
    h, w, samples, dtype = page.imagelength, page.imagewidth, page.samplesperpixel, np.dtype(page.dtype).name
    pages = len(tif.pages)
    if pages != 1 or math.prod(tif.series[0].shape) != h * w * samples:
        raise ValueError(f"{name} has {pages} pages (tifffile reads {tif.series[0].axes!r} "
                         f"{tuple(tif.series[0].shape)}); this snippet reads single-page files, one image per file")
    if (samples, int(page.photometric)) not in ((1, 1), (3, 2)) or dtype not in ("uint8", "uint16"):
        raise ValueError(f"{name}: a {dtype} TIFF with {samples} samples per pixel, photometric "
                         f"{page.photometric.name}; this snippet reads 8 and 16 bit unsigned grey (MINISBLACK, one "
                         "sample) and RGB (three samples) TIFFs")
    res = [page.tags[t].value if t in page.tags else None for t in ("XResolution", "YResolution")]
    return h, w, samples, dtype, _pixel_nm(page.description or "", *res)


def _start(at, info: ZipInfo, name: str) -> bytes:
    """The first HEAD bytes of a member's data, inflated if need be; `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == ZIP_STORED:
        return at(data, min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        return zlib.decompressobj(-15).decompress(at(data, min(SPAN, info.compress_size)), HEAD)
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _starts(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The first HEAD bytes of each member's data, read from the zip by range. Members that lie close together are
    read in one piece (io reads in 1 MiB blocks whatever is asked, and a request for a run is cheaper than one per
    member); members further apart cost one block each."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + SPAN for i in infos}
    heads: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _start(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _measure(io: IO, zip_url: str, names: list[str]) -> list[Layout]:
    """The layout of each named TIFF of a zip, from the start of the file where that holds its IFD."""
    known = MEASURED.setdefault(io, {})
    heads: dict[str, bytes] = {}
    deflated: list[str] = []
    for n in names:
        if f"{zip_url}::{n}" in known:
            continue
        try:                    # a stored member by range, or a member in the cache of a job without network
            with io.open(f"{zip_url}::{n}") as f:
                heads[n] = f.read(HEAD)
        except NeedsFetch:      # a deflated member: its first bytes are read from the zip and inflated
            deflated.append(n)
    if deflated:
        try:
            f = io.open(zip_url)
            z = ZipFile(f)
            heads.update(zip(deflated, _starts(f, [z.getinfo(n) for n in deflated], zip_url)))
        except NeedsFetch:      # a server that does not answer Range: the members are staged whole below
            pass
    for n in names:
        head, name = heads.get(n, b""), f"{zip_url}::{n}"
        if name in known:
            continue
        if head and head[:4] not in TIFF:
            raise ValueError(f"{name} is not a TIFF file (starts {head[:8]!r}); name the folder of the images in "
                             "the url's pattern, so that it matches nothing else (macOS sidecars such as "
                             "__MACOSX/a/._b.tif are not TIFF files)")
        layout = _from_head(head)
        if layout is None:      # BigTIFF, an IFD past the first HEAD bytes, several pages, another kind of image
            layout = _staged(io, name)[0]
        known[name] = layout
    return [known[f"{zip_url}::{n}"] for n in names]


def _staged(io: IO, name: str) -> tuple[Layout, Path]:
    """A TIFF member staged whole: its layout as tifffile reads it, and the local file."""
    path = io.fetch(name)
    try:
        with tifffile.TiffFile(path) as tif:
            return _from_tif(tif, name), path
    except tifffile.TiffFileError as e:
        raise ValueError(f"{name}: tifffile cannot read it: {e}") from None


def _ihdr(head: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, bit depth) from the start of a PNG mask; this snippet reads 8 and 16 bit grey masks."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r}); the masks of this snippet are PNG files")
    if len(head) < 26 or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height, depth, kind = struct.unpack(">IIBB", head[16:26])
    if kind != 0 or depth not in (8, 16):
        raise ValueError(f"{name}: a {depth} bit {PNG_KINDS.get(kind, f'colour type {kind}')} PNG; this snippet "
                         "reads 8 and 16 bit grey PNGs as masks (an RGBA or palette picture of the labels is not "
                         "a mask it can return as stored)")
    return height, width, depth


def _sizes(found: list[tuple[str, Layout]]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, and the
    smallest canvas that holds them all."""
    hs, ws = [f[1][0] for f in found], [f[1][1] for f in found]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    return (f"the {len(found)} images are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width; {', '.join(fits)}); the tallest is {found[kh][0]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{found[kw][0]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`. A file is staged when a region that meets it
    is read; the last one opened is kept, so the patches and c planes of one image cost one opening."""
    access = "plane"            # one file per z plane: a region that meets the image costs staging its member whole

    def __init__(self, io: IO, planes: list[tuple[str, Layout, str | None]], canvas: tuple[int, int], depth: int,
                 fill: int, voxel: dict[str, float] | None):
        self._io, self._planes = io, planes     # (the image, its layout, its mask or None for the raw form)
        self._canvas, self._fill, self._masks = canvas, fill, planes[0][2] is not None
        self._nc = 1 if self._masks else planes[0][1][2]
        self.axes = "zcyx" if self._nc > 1 else "zyx"
        self.shape = (len(planes), *((self._nc,) if self._nc > 1 else ()), *canvas)
        self.dtype = np.dtype(f"uint{depth}")
        self.voxel_size_nm = voxel
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = {a: np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)}
        zs, cs, ys, xs = (asked.get(a, np.int64(0)) for a in "zcyx")
        planes, chans, rows, cols = (np.atleast_1d(v) for v in (zs, cs, ys, xs))
        out = np.full((len(planes), len(chans), len(rows), len(cols)), self._fill, self.dtype)
        H, W = self._canvas
        for i, k in enumerate(planes.tolist()):
            h, w = self._planes[k][1][:2]
            top, left = (H - h) // 2, (W - w) // 2
            on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
            if len(chans) and on_y.any() and on_x.any():        # a region on the fill stages no file
                out[i][:, np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._file(k)[np.ix_(chans, rows[on_y] - top, cols[on_x] - left)]
        return out[tuple(0 if np.ndim(asked.get(a, 0)) == 0 else slice(None) for a in "zcyx")]

    def _file(self, k: int) -> np.ndarray:
        """The file of plane k as stored, (C, h, w): the image, or in the label form its mask."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the file held before is let go first
            self._last = (k, self._mask(k) if self._masks else self._image(k))
        return self._last[1]

    def _image(self, k: int) -> np.ndarray:
        name, layout, _ = self._planes[k]
        found, path = _staged(self._io, name)   # io.fetch inflates the member and checks its CRC
        if found[:4] != layout[:4]:
            raise ValueError(f"{name}: staged, it is {found[0]}x{found[1]} with {found[2]} samples of {found[3]}, "
                             f"but its first bytes stated {layout[0]}x{layout[1]} with {layout[2]} of {layout[3]} "
                             "at open")
        h, w, samples = layout[:3]
        with tifffile.TiffFile(path) as tif:
            page = tif.pages[0]
            planar = samples > 1 and int(page.planarconfig) == 2       # R, G and B stored as three planes
            if page.is_memmappable:             # uncompressed: only the rows that are asked for are read
                a = tifffile.memmap(path, page=0, mode="r")
            else:
                a = page.asarray()
        if planar:
            return a.reshape(samples, h, w)
        return np.moveaxis(a.reshape(h, w, samples), 2, 0)

    def _mask(self, k: int) -> np.ndarray:
        image, layout, name = self._planes[k]
        data = Path(self._io.fetch(name)).read_bytes()          # io.fetch inflates the member and checks its CRC
        h, w, depth = _ihdr(data[:HEAD], name)
        if (h, w) != layout[:2]:
            raise ValueError(f"{name}: the mask is {h}x{w} (height x width), but its image {image} is "
                             f"{layout[0]}x{layout[1]}; a mask is placed where its image is, so the two must be "
                             "equal")
        a = np.asarray(imagecodecs.png_decode(data))
        if a.shape != (h, w) or a.dtype != self.dtype:      # a transparent colour (tRNS) decodes with an alpha sample
            raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but the masks of this array are "
                             f"{self.dtype} grey PNGs of one sample")
        return a[None]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, images, fill, count = p.get("canvas"), p.get("images"), p.get("fill", 0), p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if images is not None and not (isinstance(images, list) and len(images) == 2 and images[0] != images[1]
                                   and all(isinstance(m, str) and m for m in images)):
        raise ValueError("params.images must be [mask text, image text], two different pieces of text: a mask's "
                         "member name with the first replaced by the second is its image's, e.g. ['--msk.png', "
                         f"'--img.tif']; got {images!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or fill < 0:
        raise ValueError(f"params.fill must be a whole number from 0 to the dtype's largest value, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if not src.urls:
        raise ValueError("the binding gives no urls")

    found: list[tuple[str, Layout, str | None]] = []    # (image, its layout, its mask in the label form)
    for url in src.urls:
        zip_url, pattern = _split(url)
        names = io.list(zip_url)
        if not pattern:
            raise ValueError(f"{url}: a url is `<zip url>::<member name or glob>` and names the "
                             f"{'masks' if images else 'images'} inside the zip, e.g. `<zip url>::scans/*--img.tif`; "
                             f"the zip has {_folders(names)}")
        masks: dict[str, str] = {}              # image -> mask
        if images is not None:      # the label form: the url names the masks, and the images are found from it
            old, new = images
            if pattern.count(old) != 1:
                raise ValueError(f"{url}: in the label form the url names the masks and must hold params.images' "
                                 f"first text {old!r} once (it is replaced by {new!r} to find the images, which "
                                 f"choose the planes); it holds it {pattern.count(old)} times. The zip has "
                                 f"{_folders(names)}")
            mask_names, pattern = _members(zip_url, pattern, names), pattern.replace(old, new)
        chosen = _members(zip_url, pattern, names)
        if images is not None:
            have = set(names)
            for n in chosen:
                mask = n.replace(new, old)
                if n.count(new) != 1 or mask not in have:
                    raise ValueError(f"{zip_url}::{n} has no mask: params.images {images} names {mask} (the "
                                     f"image's name must hold {new!r} once), which is not in the zip; it has "
                                     f"{_folders(names)}")
                masks[n] = mask
            stray = sorted(set(mask_names) - set(masks.values()))
            if stray:
                raise ValueError(f"{len(stray)} masks that {url} names have no image among {pattern!r}, e.g. "
                                 f"{stray[0]}: the planes are the images, so every mask must be the mask of one")
        layouts = _measure(io, zip_url, chosen)
        found += [(f"{zip_url}::{n}", layout, f"{zip_url}::{masks[n]}" if n in masks else None)
                  for n, layout in zip(chosen, layouts)]
    if len({f[0] for f in found}) != len(found):
        raise ValueError("the urls name the same file twice; each image is one plane")
    kinds = sorted({f[1][2:4] for f in found})
    if len(kinds) > 1:
        first = {kind: next(f[0] for f in found if f[1][2:4] == kind) for kind in kinds}
        raise ValueError("the images of one array must have one dtype and one number of samples per pixel, but "
                         + ", ".join(f"{sum(f[1][2:4] == kind for f in found)} are {kind[1]} with {kind[0]} "
                                     f"(e.g. {first[kind]})" for kind in kinds)
                         + "; choose the images of one kind with the urls' patterns")
    samples, dtype = kinds[0]

    rest, left = found, ""      # `left`: what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in found if f[1][0] > skip_fitting[0] or f[1][1] > skip_fitting[1]]
        left = (f"; of the {len(found)} images the urls name, {len(found) - len(rest)} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    what = f"each image is {dtype} {'RGB (the c axis)' if samples == 3 else 'grey'}"
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(rest)}{left}; {what}. Images larger than the canvas raise, or are left out with "
                         "skip_larger: true")
    H, W = canvas
    larger = [f for f in rest if f[1][0] > H or f[1][1] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. {larger[0][0]} "
                         f"({larger[0][1][0]}x{larger[0][1][1]}); {_sizes(rest)}{left}. Nothing is cropped: give a "
                         "canvas that holds them, or skip_larger: true to leave them out of the array")
    planes = [f for f in rest if f[1][0] <= H and f[1][1] <= W]
    if not planes:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(planes):
        raise ValueError(f"params.count is {count}, but the urls and the size params choose {len(planes)} images "
                         f"(of {len(found)} the urls name)")

    depth = int(dtype[4:])
    if images is not None:      # the masks' dtype, from the first of them (a small file, staged whole)
        mask = planes[0][2]
        with open(io.fetch(mask), "rb") as f:
            depth = _ihdr(f.read(HEAD), mask)[2]
    if fill >= 1 << depth:
        raise ValueError(f"params.fill is {fill}, but the files are {depth} bit: at most {(1 << depth) - 1}")
    # a pixel size only where every image of the array states one and they agree; z is the images' order, no length
    sizes = [f[1][4] for f in planes]
    voxel = None
    if all(s is not None and math.isclose(s[0], sizes[0][0], rel_tol=1e-6)
           and math.isclose(s[1], sizes[0][1], rel_tol=1e-6) for s in sizes):
        voxel = {"y": sizes[0][0], "x": sizes[0][1]}
    return _Canvas(io, planes, (H, W), depth, fill, voxel)
