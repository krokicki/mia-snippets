"""Grey single-plane images of differing height and width, TIFF or PNG whatever their names say, chosen by glob
from the members of a zip, one image per z plane.

A file is a PNG or a TIFF by its first bytes: a folder of `*.png` may hold TIFFs (a mask written by tifffile under
a `.png` name). An array has one shape, so every plane is a canvas (height, width): an image's pixels sit unchanged
in the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled. The array is uint16:
files of 8 and of 16 unsigned bits may be mixed, and an 8-bit file's values are returned as they are.

Each url names one zip; `params.glob` picks the images inside it. The planes are ordered by a key taken from each
member's name (`params.key`), so that two folders that name one image differently (`tifs/7_xy.tif`,
`masks/7_xy_masks.png`) give arrays in the same order. The canvas is `params.canvas`, or, without it, the largest
height and the largest width among the images, which `open_array` reads from every image's header. No pixel is
decoded at open; `read` decodes the images it needs.
"""
import re
import struct
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
DTYPE = np.dtype("uint16")  # of every array: the files are unsigned, of 8 or 16 bits
OFFER_MAX = 40              # folders listed in an error
Key = tuple[str, ...]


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


class _File:
    """One image: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"

    def size(self) -> tuple[int, int]:
        """(height, width) from the file's header; a file this snippet does not read raises. A PNG's header is
        its first 29 bytes; a TIFF's tags may follow its pixels, so a TIFF member is read (and inflated) whole."""
        with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
            head = member.read(PNG_HEAD)
            if head[:8] == PNG:
                return _png_size(head, self.name)
            if head[:4] not in TIFF:
                raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {head[:8]!r}")
            data = head + member.read()
        with _tiff(data, self.name) as tif:
            return _tiff_size(tif, self.name)

    def pixels(self) -> np.ndarray:
        """The image decoded whole, (height, width), unsigned 8 or 16 bit."""
        data = self.zip.zf.read(self.info)      # zipfile inflates the member and checks its CRC
        if data[:8] == PNG:
            size = _png_size(data, self.name)
            img = np.asarray(imagecodecs.png_decode(data))
            if img.shape != size or img.dtype.kind != "u" or img.dtype.itemsize > 2:    # a transparent grey (tRNS)
                raise ValueError(f"{self.name}: a grey PNG of {size[0]}x{size[1]} decoded as {img.dtype} "
                                 f"{img.shape}; this snippet reads grey PNGs without transparency only")
            return img
        if data[:4] not in TIFF:
            raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {data[:8]!r}")
        with _tiff(data, self.name) as tif:
            return np.asarray(tif.asarray(series=0)).reshape(_tiff_size(tif, self.name))


def _png_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) from a PNG's IHDR, for a grey image of 8 or 16 bits. Colour, alpha, palette and 1/2/4-bit
    files raise (the decoder turns a palette's indices into colours and rescales low bit depths to 0..255)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour != 0 or bits not in (8, 16):
        raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a "
                         "sample; this snippet reads grey images of 8 or 16 unsigned bits only (PNG colour type "
                         "0, no alpha, no palette)")
    return height, width


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    """The member's bytes as a TIFF; bytes that start like a TIFF and are none raise with the file's name."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_size(tif: tifffile.TiffFile, name: str) -> tuple[int, int]:
    """(height, width) of a TIFF that holds one grey plane of 8 or 16 unsigned bits; any other TIFF raises and
    says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    if len(tif.pages) != 1 or len(tif.series) != 1 or axes != "YX":
        raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                         f"axes {series.axes!r} {tuple(series.shape)}; this snippet reads one grey (YX) plane per "
                         "file")
    dtype = np.dtype(series.dtype)
    # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities, and it is not applied
    if dtype.kind != "u" or dtype.itemsize > 2 or int(page.photometric) != 1:
        raise ValueError(f"{name}: a TIFF of {dtype.name} samples, photometric {page.photometric!r}; this "
                         "snippet reads grey images of 8 or 16 unsigned bits only (photometric MINISBLACK: no "
                         "palette, no inverted grey)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"])


class _Canvas:
    axes = "zyx"                # z is there for one image too
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid
    dtype = DTYPE

    def __init__(self, files: list[_File], canvas: tuple[int, int], measured: bool):
        self._files = files                             # one per z plane
        self._canvas, self._measured = canvas, measured
        self.shape = (len(files), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._files))[z])[idx].copy()  # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, DTYPE)[idx].shape), DTYPE)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: image k, decoded whole, in the centre of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels()
        (h, w), (H, W) = img.shape, self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        y, x = (H - h) // 2, (W - w) // 2
        plane = np.zeros(self._canvas, DTYPE)
        plane[y:y + h, x:x + w] = img           # an 8-bit file's values, unchanged, in 16 bits
        self._last = (k, plane)
        return plane


def _natural(key: Key) -> list[list[tuple[int, int | str]]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text."""
    return [[(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", part) if t] for part in key]


def _offer(infos: list[ZipInfo]) -> str:
    """What a zip holds, as file counts by folder and extension: an error's reader chooses a glob from it."""
    counts: dict[str, dict[str, int]] = {}
    for info in infos:
        folder, _, base = info.filename.rpartition("/")
        ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
        by_ext = counts.setdefault(folder + "/" if folder else "(top level)", {})
        by_ext[ext] = by_ext.get(ext, 0) + 1
    lines = [f"{folder!r}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    more = [f"... ({len(lines)} folders in all)"] if len(lines) > OFFER_MAX else []
    return f"it holds {len(infos)} files: " + "; ".join(lines[:OFFER_MAX] + more)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    glob, key, canvas = (src.params.get(k) for k in ("glob", "key", "canvas"))
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'images/*.tif', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    rx = None
    if key is not None:
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key must be a regular expression with a capture group, got {key!r}")
        try:
            rx = re.compile(key)
        except re.error as e:
            raise ValueError(f"params.key {key!r} is not a regular expression: {e}") from None
        if not rx.groups:
            raise ValueError(f"params.key {key!r} has no capture group; a file's key is what its groups capture")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    by_key: dict[Key, _File] = {}
    for url in urls:
        try:
            z = _Zip(url, io)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        infos = [i for i in z.zf.infolist() if not i.is_dir()]
        matched = sorted((i for i in infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_offer(infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    raise ValueError(f"params.key {key!r} does not match the base name {base!r} of {file.name}; "
                                     "it is matched against the whole base name of every file, extension included")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    files = [by_key[k] for k in sorted(by_key, key=_natural)]
    if canvas is not None:
        h, w = files[0].size()      # the first image's header only: the others are checked when they are read
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "image, or leave params.canvas out and the snippet measures the largest height and "
                             "width itself")
        return _Canvas(files, (canvas[0], canvas[1]), False)
    # every image's header, in the order the images lie in their zip: a range-read zip is then read front to back
    sizes = [f.size() for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))]
    return _Canvas(files, (max(h for h, _ in sizes), max(w for _, w in sizes)), True)
