"""One 8-bit grey image per file, GIF or single-page grey TIFF (told apart by the file's first bytes, whatever
the name says), from zip members or directory files chosen by glob (or listed one by one), stacked along z as
`uint8` `zyx`.

A GIF stores palette indices. A pixel's value here is the grey level of its colour table entry, never the
stored index: the file must hold one image that covers its whole screen, and every colour its pixels use must
have R = G = B and must not be the transparent one, else decoding raises and lists what the file holds. A TIFF
(a few files of a GIF folder can be TIFFs under a `.gif` name) is read as stored and must be one `uint8`
`MINISBLACK` page.

Planes are in glob order (sorted by name) unless `pair_urls` is given: then plane k is the file whose stem is
the stem of file k of `pair_urls` (the urls of the array this one pairs with). Open fails unless every file of
`pair_urls` has its file here, and unless every file here has one there or `unpaired: drop` leaves those out.

`open_array` reads the first file only; `read` fetches the files it needs, one file per z plane.
"""
import struct
from io import BytesIO

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

GIF = (b"GIF87a", b"GIF89a")
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
UNPAIRED = ("drop",)
EXTENSION, IMAGE, TRAILER = 0x21, 0x2C, 0x3B    # the first byte of each GIF block
GRAPHIC_CONTROL, PLAIN_TEXT = 0xF9, 0x01        # extensions: the first may name a transparent index for the
                                                # image (or plain text block) that follows it
SHOWN = 8                                       # how many colours, stems or names an error lists


def _cut(url: str) -> ValueError:
    return ValueError(f"{url}: a truncated GIF (the file ends inside a block, or has no trailer)")


def _table(data: bytes, pos: int, flags: int, url: str) -> tuple[np.ndarray, int]:
    """The colour table at `pos` as (N, 3) uint8, N = 2 ** (the low 3 bits of `flags` + 1), and where it ends."""
    end = pos + 3 * (2 << (flags & 7))
    if end > len(data):
        raise _cut(url)
    return np.frombuffer(data[pos:end], np.uint8).reshape(-1, 3), end


def _sub_blocks(data: bytes, pos: int, url: str) -> tuple[bytes, int]:
    """The first of the data sub-blocks at `pos` (b"" when there is none) and where their terminator ends."""
    first = None
    while pos < len(data):
        n = data[pos]
        if n == 0:
            return first or b"", pos + 1
        if first is None:
            first = data[pos + 1:pos + 1 + n]
        pos += 1 + n
    raise _cut(url)


def _gif(data: bytes, url: str) -> np.ndarray:
    """A GIF of one image as (Y, X) uint8: the grey level of each pixel's colour table entry."""
    if len(data) < 13:
        raise _cut(url)
    width, height, flags = struct.unpack("<HHB", data[6:11])
    if not width or not height:
        raise ValueError(f"{url}: a GIF with a {width}x{height} screen")
    pos, table = 13, None
    if flags & 0x80:                        # a global colour table follows the screen descriptor
        table, pos = _table(data, pos, flags, url)
    # each image: (left, top, width, height), its own colour table or None, its transparent index or None
    images: list[tuple[tuple[int, int, int, int], np.ndarray | None, int | None]] = []
    clear = None                            # the transparent index a graphic control extension gives the next image
    while True:
        if pos >= len(data):
            raise _cut(url)
        kind, pos = data[pos], pos + 1
        if kind == TRAILER:
            break
        if kind == EXTENSION:
            if pos >= len(data):
                raise _cut(url)
            label = data[pos]
            first, pos = _sub_blocks(data, pos + 1, url)
            if label == GRAPHIC_CONTROL:
                if len(first) != 4:
                    raise ValueError(f"{url}: a graphic control extension of {len(first)} bytes, not 4")
                clear = first[3] if first[0] & 1 else None
            elif label == PLAIN_TEXT:       # the other block a graphic control extension can belong to
                clear = None
        elif kind == IMAGE:
            if pos + 10 > len(data):
                raise _cut(url)
            *box, packed = struct.unpack("<HHHHB", data[pos:pos + 9])
            pos, local = pos + 9, None
            if packed & 0x80:
                local, pos = _table(data, pos, packed, url)
            _, pos = _sub_blocks(data, pos + 1, url)      # past the LZW code size byte and the compressed pixels
            images.append(((box[0], box[1], box[2], box[3]), local, clear))
            clear = None
        else:
            raise ValueError(f"{url}: byte {kind:#04x} at offset {pos - 1} starts no GIF block (0x21 extension, "
                             "0x2c image, 0x3b trailer); the file is damaged")
    if len(images) != 1:
        boxes = ", ".join(f"{w}x{h} at ({x}, {y})" for (x, y, w, h), _, _ in images[:SHOWN])
        raise ValueError(f"{url}: a GIF of {len(images)} images on a {width}x{height} screen"
                         + (f" ({boxes}{', ...' if len(images) > SHOWN else ''})" if images else "")
                         + "; this snippet reads files of one image, since the frames of an animation or the "
                         "tiles of a screen are not one plane")
    box, local, clear = images[0]
    if box != (0, 0, width, height):
        raise ValueError(f"{url}: the GIF's image is {box[2]}x{box[3]} at ({box[0]}, {box[1]}) on a "
                         f"{width}x{height} screen, so the screen's other pixels have no value in the file")
    colours = table if local is None else local
    if colours is None:
        raise ValueError(f"{url}: a GIF without a colour table, so its pixels' indices have no colour")
    # giflib (through imagecodecs) undoes the LZW coding and the interlacing and returns the stored indices; it
    # raises on a file whose pixel data ends early
    idx = np.asarray(imagecodecs.gif_decode(data, index=0, asrgb=False))
    if idx.shape != (height, width) or idx.dtype != np.uint8:
        raise ValueError(f"{url}: indices decoded as {idx.dtype} {idx.shape}, the header says uint8 "
                         f"{(height, width)}")
    used = np.flatnonzero(np.bincount(idx.ravel(), minlength=256))
    if used[-1] >= len(colours):
        raise ValueError(f"{url}: pixel index {int(used[-1])} is outside the GIF's {len(colours)}-colour table")
    if clear is not None and clear in used:
        raise ValueError(f"{url}: the GIF's pixels use index {clear}, which its graphic control extension makes "
                         "transparent, so they have no grey level")
    lut = colours[used]
    tinted = [(int(i), tuple(int(v) for v in c)) for i, c in zip(used, lut) if not c[0] == c[1] == c[2]]
    if tinted:
        raise ValueError(f"{url}: {len(tinted)} of the {len(used)} colours the GIF's pixels use are not greys "
                         f"(R = G = B), so those pixels have no grey level; index: (R, G, B) of the first: "
                         + ", ".join(f"{i}: {c}" for i, c in tinted[:SHOWN])
                         + ". This snippet reads grey GIFs only (grey images, and masks whose classes are "
                         "grey levels)")
    grey = np.zeros(256, np.uint8)
    grey[:len(colours)] = colours[:, 0]
    return grey[idx]


def _tiff(data: bytes, url: str) -> np.ndarray:
    """A TIFF of one grey 8-bit page as (Y, X) uint8, as stored."""
    with tifffile.TiffFile(BytesIO(data)) as tif:
        series, page = tif.series[0], tif.pages[0]
        holds = (f"{len(tif.pages)} page(s), {len(tif.series)} series, axes {series.axes!r} "
                 f"{tuple(series.shape)}, {series.dtype}, photometric {page.photometric.name}")
        if (len(tif.pages) != 1 or len(tif.series) != 1 or series.axes != "YX" or series.dtype != np.uint8
                or page.photometric.name != "MINISBLACK"):
            raise ValueError(f"{url}: a TIFF of {holds}; this snippet reads a TIFF only as one uint8 grey "
                             "(MINISBLACK) page beside grey GIFs, see image-tiles-glob-krokicki-9 for other "
                             "TIFF tiles and tiff-zip-member for stacks")
        return np.asarray(series.asarray())


def _decode(data: bytes, url: str) -> np.ndarray:
    """The file's one image as (Y, X) uint8, by its magic bytes (a file's name is not trusted)."""
    if data[:6] in GIF:
        return _gif(data, url)
    if data[:4] in TIFF:
        return _tiff(data, url)
    raise ValueError(f"{url}: not a GIF or TIFF file: header={data[:8]!r}; this snippet reads GIF (GIF87a, "
                     "GIF89a) and single-page grey TIFF, see image-tiles-glob-krokicki-9 for PNG and JPEG")


class _Tiles:
    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        first = self._load(0)                               # (Y, X); every file must match
        self._plane_shape: tuple[int, ...] = first.shape
        self.dtype = np.dtype(np.uint8)
        self.axes = ("z" if len(urls) > 1 else "") + "yx"
        self.shape: tuple[int, ...] = ((len(urls),) if len(urls) > 1 else ()) + first.shape
        self.access = "plane"           # one file per z plane: any region of it costs the whole file
        self.voxel_size_nm = None       # a GIF states no pixel size; TIFF resolution tags describe print size
        self._last: tuple[int, np.ndarray] = (0, first)     # the last file decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X), checked against file 0."""
        if self._last[0] == k:
            return self._last[1]
        a = self._load(k)
        if a.shape != self._plane_shape:
            raise ValueError(f"{self._urls[k]}: {a.shape[1]}x{a.shape[0]} pixels, the first file "
                             f"{self._urls[0]} has {self._plane_shape[1]}x{self._plane_shape[0]}; all files "
                             "of one array must agree (bind each size as its own array)")
        self._last = (k, a)
        return a

    def _load(self, k: int) -> np.ndarray:
        url = self._urls[k]
        try:
            with self._io.open(url) as fh:
                data = fh.read()
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            data = self._io.fetch(url).read_bytes()
        return _decode(data, url)


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files, sorted by name; other urls
    pass through. Binding order is kept across urls."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what}: no urls")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _stem(url: str) -> str:
    """The file's name without its directories and its last extension."""
    name = url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _by_stem(urls: list[str], what: str) -> dict[str, str]:
    """stem -> url, in the order of `urls`; two files with one stem raise."""
    out: dict[str, str] = {}
    for url in urls:
        stem = _stem(url)
        if stem in out:
            raise ValueError(f"{what}: {out[stem]} and {url} have the same stem {stem!r}, so stems do not pair "
                             "files one to one")
        out[stem] = url
    return out


def _paired(urls: list[str], others: list[str], drop: bool) -> list[str]:
    """`urls` in the order of `others`: for each k the file whose stem is the stem of others[k]. A file of `urls`
    without a partner is left out when `drop`, and raises otherwise."""
    mine, theirs = _by_stem(urls, "urls"), _by_stem(others, "params.pair_urls")
    missing = [k for k in theirs if k not in mine]
    extra = [k for k in mine if k not in theirs]
    if missing or (extra and not drop):
        raise ValueError(
            f"the stems of the {len(mine)} urls and of the {len(theirs)} params.pair_urls do not pair: "
            f"{len(missing)} of pair_urls have no file here (first {missing[:SHOWN]}), {len(extra)} files here "
            f"have none in pair_urls (first {extra[:SHOWN]})"
            + ("; params.unpaired: drop leaves those out, for an array paired with one that covers a part of it"
               if extra and not drop else ""))
    return [mine[k] for k in theirs]


def open_array(src: Source, io: IO) -> Array:
    pair, unpaired = src.params.get("pair_urls"), src.params.get("unpaired")
    if unpaired is not None and (unpaired not in UNPAIRED or pair is None):
        raise ValueError(f"params.unpaired must be one of {UNPAIRED} and needs params.pair_urls, got "
                         f"{unpaired!r}")
    urls = _expand(list(src.urls), io, "urls")
    if pair is not None:
        if not isinstance(pair, list) or not pair or not all(isinstance(u, str) for u in pair):
            raise ValueError(f"params.pair_urls must be a list of urls, got {pair!r}")
        urls = _paired(urls, _expand(pair, io, "params.pair_urls"), unpaired == "drop")
    return _Tiles(io, urls)
