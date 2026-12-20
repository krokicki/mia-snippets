"""Pictures of differing height and width, TIFF or PNG whatever their names say, chosen by glob from the members of
a zip, one image per z plane on a canvas; and their masks as binary masks whose foreground the binding names by the
values the files store, 0 among them.

A file is a PNG or a TIFF by its first bytes, and the first file says what the array is:

- colour pictures (8-bit RGB, 3 or 4 samples a pixel): zcyx uint8, c = R, G, B. A fourth sample is left out where
  it is 255 on every pixel of a picture and raises otherwise, until the binding says `alpha: ignore`;
- grey images (one plane of 8 or 16 unsigned bits): zyx uint16, values unchanged, files of 8 and 16 bits mixed;
- masks, which are files of one sample a pixel bound with `values` and `foreground`: zyx uint8, 255 where the
  file stores a value of `foreground` and 0 elsewhere. `values` lists every value the files store and a file that
  holds another raises when it is read. `foreground` may name 0: a mask that draws its objects as 0 on a ground
  of 255 is turned round. A mask may be a palette TIFF: its stored indices are read and its colormap, which only
  says how a viewer shows them (ImageJ's inverting LUT shows a stored 255 black), is never applied.

An array has one shape, so every plane is a canvas (height, width): an image sits in the centre of its plane, at
row (H - h) // 2 and column (W - w) // 2, and the rest of the plane is 0. A mask is made binary BEFORE it is
placed, so the plane around a smaller mask is background whatever value the file writes its background as.
Nothing is cropped or resampled. Pictures and masks place alike, so a picture and its mask of the same size pair
plane for plane and pixel for pixel; `pictures` has that size checked.

Each url names one zip; `params.glob` picks the images inside it. The planes are ordered by a key taken from each
member's name (`params.key`). The canvas is `params.canvas`, or, without it, the largest height and the largest
width among the images, read from every image's header at open. No pixel is decoded at open (but for the listing
that an open without `values` or `foreground` fails with); `read` decodes the images it needs and returns the
region it is asked for.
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
TIFF_HEAD = 1 << 16         # bytes of a TIFF tried first for its tags: they lead the file as most writers lay it out
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
GREY, RGB, PALETTE = "grey", "colour", "palette"    # what a file is
FOREGROUND = 255            # what a mask array holds on the labelled class
OFFER_MAX = 40              # folders, names or values listed in an error
READS = ("this snippet reads one image per file: an RGB picture of 8 bits a sample with 3 or 4 samples a pixel "
         "(PNG colour types 2 and 6; a TIFF of one page, axes YXS or SYX, photometric RGB), a grey plane of 8 or "
         "16 unsigned bits (PNG colour type 0; a TIFF of one page, axes YX, photometric MINISBLACK) or, as a mask "
         "only, a palette TIFF of one page of 8 or 16 unsigned bits (photometric PALETTE), read as the indices it "
         "stores")
Key = tuple[str, ...]
Layout = tuple[int, int, str]   # height, width, GREY, RGB or PALETTE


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
            raise ValueError(f"{url} is not a zip ({e}); a url names the zip that holds the images, and "
                             "params.glob the images inside it") from e
        self.infos = [i for i in self.zf.infolist() if not i.is_dir()]


class _File:
    """One image: its zip, its member and the name errors call it by."""

    def __init__(self, z: _Zip, info: ZipInfo):
        self.zip, self.info = z, info
        self.name = f"{z.url}::{info.filename}"
        self._layout: Layout | None = None

    def layout(self) -> Layout:
        """(height, width, kind) from the file's header; a file this snippet does not read raises. A PNG's header
        is its first 29 bytes. A TIFF's tags are looked for in its first 64 KiB, and where they are not all there
        (they may follow the pixels) the member is read, and inflated, whole."""
        if self._layout is None:
            with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
                head = member.read(PNG_HEAD)
                if head[:8] == PNG:
                    self._layout = _png_layout(head, self.name)
                    return self._layout
                if head[:4] not in TIFF:
                    raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {head[:8]!r}")
                head += member.read(TIFF_HEAD - len(head))
            try:
                if _first_ifd(head) >= len(head):       # the tags follow the pixels (Microsoft ICE, Photoshop)
                    raise LookupError("the first page's tags lie past the head")
                # the first page's tags alone: ImageJ's series would be checked against the length of the file
                with tifffile.TiffFile(BytesIO(head), is_imagej=False) as tif:
                    self._layout = _tiff_layout(tif, self.name)
            except Exception:       # tags or their values past the head: the whole file says what it is
                with _tiff(self.zip.zf.read(self.info), self.name) as tif:
                    self._layout = _tiff_layout(tif, self.name)
        return self._layout

    def pixels(self) -> tuple[np.ndarray, np.ndarray | None]:
        """The image decoded whole, (height, width) for a file of one sample a pixel and (height, width, 3 or 4)
        for a colour one, and a palette file's colormap (3 x entries, 16 bits a colour), which is not applied."""
        data = self.zip.zf.read(self.info)      # zipfile inflates the member and checks its CRC
        if data[:8] == PNG:
            h, w, kind = self._layout = _png_layout(data, self.name)
            img = np.asarray(imagecodecs.png_decode(data))
            # a file that names a transparent colour (tRNS) decodes with one sample more than its header says
            if img.shape[:2] != (h, w) or (img.ndim != 2 if kind == GREY else img.ndim != 3 or img.dtype != np.uint8):
                raise ValueError(f"{self.name}: a {kind} PNG of {h}x{w} decoded as {img.dtype} {img.shape}; a grey "
                                 "PNG with a transparent colour is not read")
            return img, None
        if data[:4] not in TIFF:
            raise ValueError(f"{self.name} is neither a PNG nor a TIFF: its first bytes are {data[:8]!r}")
        with _tiff(data, self.name) as tif:
            h, w, kind = self._layout = _tiff_layout(tif, self.name)
            series = tif.series[0]
            img = np.asarray(tif.asarray(series=0))     # a palette page comes as its indices
            if kind == PALETTE:
                return img.reshape(h, w), np.asarray(tif.pages[0].colormap)
            if kind == GREY:
                return img.reshape(h, w), None
            axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
            img = img.reshape([n for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"])
            return img.transpose([axes.index(a) for a in "YXS"]), None      # separate sample planes (SYX) to YXS


def _png_layout(head: bytes, name: str) -> Layout:
    """A PNG's IHDR: grey of 8 or 16 bits, or RGB of 8 bits with alpha or without. Palette, grey with alpha and
    1/2/4-bit files raise (the decoder turns a palette's indices into colours and rescales low bit depths)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour == 0 and bits in (8, 16):
        return height, width, GREY
    if colour in (2, 6) and bits == 8:
        return height, width, RGB
    raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample; "
                     f"{READS}")


def _first_ifd(head: bytes) -> int:
    """Where a TIFF's header says its first page's tags start: 4 bytes at 4, or 8 bytes at 8 in a BigTIFF."""
    order = "<" if head[:2] == b"II" else ">"
    big = head[2:4] in (b"+\x00", b"\x00+")
    return int(struct.unpack_from(order + ("Q" if big else "I"), head, 8 if big else 4)[0])


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    """The member's bytes as a TIFF; bytes that start like a TIFF and are none raise with the file's name."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_layout(tif: tifffile.TiffFile, name: str) -> Layout:
    """A TIFF of one RGB picture, one grey plane or one palette plane; any other raises and says what it holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples, sizes = np.dtype(series.dtype), int(page.samplesperpixel), dict(zip(series.axes, series.shape))
    if len(tif.pages) == 1 and len(tif.series) == 1:
        photometric = int(page.photometric)
        if axes == "YX" and dtype.kind == "u" and dtype.itemsize <= 2 and samples == 1:
            # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities
            if photometric == 1:
                return int(sizes["Y"]), int(sizes["X"]), GREY
            if photometric == 3 and page.colormap is not None:
                return int(sizes["Y"]), int(sizes["X"]), PALETTE
        if sorted(axes) == sorted("YXS") and dtype == np.uint8 and photometric == 2 and samples in (3, 4):
            return int(sizes["Y"]), int(sizes["X"]), RGB
    raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                     f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
                     f"{page.photometric!r}; {READS}")


def _tally(img: np.ndarray) -> dict[int, int]:
    """The values an image of one sample a pixel stores and the number of pixels of each."""
    if img.dtype == np.uint8:
        counts = np.bincount(img.ravel(), minlength=256)
        return {int(v): int(counts[v]) for v in np.flatnonzero(counts)}
    return {int(v): int(n) for v, n in zip(*np.unique(img, return_counts=True))}


def _border(img: np.ndarray) -> np.ndarray:
    """The pixels of the first and last row and the first and last column, each once."""
    return np.concatenate([img[0], img[-1], img[1:-1, 0], img[1:-1, -1]]) if img.shape[0] > 1 else img[0]


def _shown(colormap: np.ndarray, value: int) -> str:
    """How a viewer that applies the colormap shows a stored value: its entry, as 8 bits a colour."""
    if value >= colormap.shape[1]:
        return "no colour (the colormap has no entry for it)"
    r, g, b = (int(c) >> 8 for c in colormap[:, value])
    return f"grey {r}" if r == g == b else f"colour ({r}, {g}, {b})"


def _some(items: list, limit: int = OFFER_MAX, sep: str = ", ") -> str:
    return sep.join(str(i) for i in items[:limit]) + (f"{sep}... ({len(items)} in all)" if len(items) > limit else "")


def _run(index: np.ndarray) -> slice | np.ndarray:
    """An index array as a slice when it counts up by one (the usual region), else as it is."""
    if index.size == 1 or (index.size > 1 and index[1] - index[0] == 1):
        return slice(int(index[0]), int(index[-1]) + 1)
    return index


class _Canvas:
    access = "plane"            # one file per z plane: any y/x region costs inflating and decoding that image
    voxel_size_nm = None        # the files of one array need not share a pixel size, and a plane has one grid

    def __init__(self, files: list[_File], canvas: tuple[int, int], kind: str, measured: bool, ignore_alpha: bool,
                 values: list[int] | None, foreground: list[int] | None, pictures: list[_File] | None):
        self._files, self._pictures = files, pictures       # one per z plane
        self._canvas, self._kind, self._measured, self._ignore_alpha = canvas, kind, measured, ignore_alpha
        self._values, self._foreground = values, foreground
        self.axes = "zcyx" if kind == RGB else "zyx"        # z is there for one image too; c is R, G, B
        self.shape = (len(files), 3, *canvas) if kind == RGB else (len(files), *canvas)
        self.dtype = np.dtype("uint8" if kind == RGB or values is not None else "uint16")
        self._last: tuple[int, np.ndarray] | None = None    # the last image decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = index[0].ravel(), index[-2].ravel(), index[-1].ravel()
        chans = index[1].ravel() if self._kind == RGB else None
        middle = () if chans is None else (chans.size,)
        out = np.zeros((planes.size, *middle, rows.size, cols.size), self.dtype)
        for i, k in enumerate(planes.tolist()):
            img = self._image(k)            # decoded whatever the region: its size says where the fill is
            (h, w), (H, W) = img.shape[:2], self._canvas
            top, left = (H - h) // 2, (W - w) // 2
            # the rows and columns asked for that lie in the image: one run of the region, as it is a slice
            inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
            inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
            if not (inside_y.size and inside_x.size):
                continue
            block = img[_run(rows[inside_y] - top)][:, _run(cols[inside_x] - left)]
            ys, xs = slice(inside_y[0], inside_y[-1] + 1), slice(inside_x[0], inside_x[-1] + 1)
            if chans is None:
                out[i, ys, xs] = block
            elif chans.size:
                out[i, :, ys, xs] = block[:, :, chans].transpose(2, 0, 1)
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _image(self, k: int) -> np.ndarray:
        """Image k decoded whole and checked: (h, w) of a grey array or a binary mask, (h, w, 3) of a colour one."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img, colormap = file.pixels()
        (h, w), (H, W) = img.shape[:2], self._canvas
        kind = RGB if img.ndim == 3 else GREY
        if kind != self._kind:
            raise ValueError(f"{file.name} is a {kind} image of {h}x{w}, and the array's first file "
                             f"({self._files[0].name}) is a {self._kind} one; an array holds files of one kind, so "
                             "choose them apart with params.glob")
        if colormap is not None and self._values is None:
            raise ValueError(_not_grey(file))
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        if self._pictures is not None:
            picture = self._pictures[k]
            ph, pw, _ = picture.layout()
            if (ph, pw) != (h, w):
                raise ValueError(f"{file.name} is {h}x{w} (height x width) and its picture {picture.name} is "
                                 f"{ph}x{pw}: each would sit in the centre of its plane by itself, and the files "
                                 "do not say how a mask of another size lies on its picture")
        if kind == RGB:
            img = self._opaque(file, img)
        elif self._values is not None:
            img = self._mask(file, img)
        self._last = (k, img)
        return img

    def _opaque(self, file: _File, img: np.ndarray) -> np.ndarray:
        """R, G, B of a picture; a fourth sample that is not 255 everywhere raises unless the binding ignores it."""
        if img.shape[2] == 4 and not self._ignore_alpha:
            clear = img[:, :, 3] != 255
            if clear.any():
                rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
                alpha = img[:, :, 3][clear]
                raise ValueError(
                    f"{file.name}: {int(clear.sum())} of the picture's {clear.size} pixels ({clear.mean():.2%}) are "
                    f"not opaque: its fourth sample is {int(alpha.min())}..{int(alpha.max())} there, in rows "
                    f"{int(rows[0])}..{int(rows[-1])} and columns {int(cols[0])}..{int(cols[-1])} of "
                    f"{img.shape[0]}x{img.shape[1]}. The fourth sample is left out only where it is 255 on every "
                    "pixel of a picture: the array has no way to say which pixels a file does not show. "
                    "params.alpha: ignore reads the stored R, G, B of every pixel whatever the fourth sample says")
        return img[:, :, :3]

    def _mask(self, file: _File, img: np.ndarray) -> np.ndarray:
        """A mask whose stored values are all listed, as 255 where it stores a foreground value and 0 elsewhere."""
        found = _tally(img)
        other = sorted(set(found) - set(self._values or []))
        if other:
            raise ValueError(
                f"{file.name} stores {_some([f'{v} ({n} pixels)' for v, n in found.items()])}, and {_some(other)} "
                f"is not in params.values {self._values}. List every value the masks store, and in "
                "params.foreground those that are the labelled class; params.values [] lists the values of every "
                "file")
        table = np.zeros(int(np.iinfo(img.dtype).max) + 1, np.uint8)     # stored value -> 255 or 0
        table[[v for v in self._foreground or [] if v < table.size]] = FOREGROUND
        return table[img]


def _not_grey(file: _File) -> str:
    return (f"{file.name} is a palette TIFF: it stores an index per pixel and a colormap that says how a viewer "
            "shows each index, so its values are classes and not intensities. It is read as a mask only: bind it "
            "with params.values (the indices the files store; [] lists them) and params.foreground (those of the "
            "labelled class)")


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
    return f"it holds {len(infos)} files: " + _some(lines, sep="; ")


def _keyed(zips: list[_Zip], glob: str, rx: re.Pattern | None, param: str) -> dict[Key, _File]:
    """The files a glob chooses in the zips, by key; no match, a name the key does not fit and two files of one
    key raise."""
    by_key: dict[Key, _File] = {}
    for z in zips:
        matched = sorted((i for i in z.infos if fnmatchcase(i.filename, glob)), key=lambda i: i.filename)
        if not matched:
            raise ValueError(f"no member of {z.url} matches params.{param} {glob!r}; {_offer(z.infos)}")
        for info in matched:
            file = _File(z, info)
            base = info.filename.rpartition("/")[2]
            if rx is None:
                k: Key = (base.rpartition(".")[0] or base,)
            else:
                m = rx.fullmatch(base)
                if m is None:
                    names = [i.filename.rpartition("/")[2] for i in matched]
                    raise ValueError(f"params.key {rx.pattern!r} does not match the base name {base!r} of "
                                     f"{file.name}; it is matched against the whole base name of every file, "
                                     f"extension included. params.{param} matches: {_some(names, 12)}")
                k = tuple(g or "" for g in m.groups())
            if k in by_key:
                raise ValueError(f"{by_key[k].name} and {file.name} have the same key {k}; "
                                 + ("params.key must tell the files of one array apart" if rx is not None else
                                    "without params.key the key is the base name without its extension"))
            by_key[k] = file
    return by_key


def _whole(value: object, least: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _survey(files: list[_File]) -> str:
    """Every mask decoded: the values they store, with the files and pixels that hold each, how many of those
    pixels lie on the border of their image, and what a palette file's colormap shows the value as."""
    held: dict[int, list[str]] = {}
    pixels: dict[int, int] = {}
    edge: dict[int, int] = {}
    shown: dict[int, list[str]] = {}
    total = rim = palettes = 0
    for f in files:
        img, colormap = f.pixels()
        if img.ndim != 2:
            raise ValueError(f"{f.name} is a colour picture; params.values and params.foreground are for masks, "
                             "files of one sample a pixel")
        total, rim, palettes = total + img.size, rim + _border(img).size, palettes + (colormap is not None)
        for v, n in _tally(img).items():
            held.setdefault(v, []).append(f.info.filename)
            pixels[v] = pixels.get(v, 0) + n
            if colormap is not None and _shown(colormap, v) not in shown.setdefault(v, []):
                shown[v].append(_shown(colormap, v))
        for v, n in _tally(_border(img)).items():
            edge[v] = edge.get(v, 0) + n
    lines = [f"{v} in {len(held[v])} files" + (f" ({_some(held[v], 3)})" if len(held[v]) < len(files) else "")
             + f", {pixels[v]} pixels ({pixels[v] / total:.2%}), {edge.get(v, 0)} of the {rim} pixels on the image "
             "borders" + (f", shown as {' or '.join(shown[v])} by the colormap" if v in shown else "")
             for v in sorted(held)]
    look = (f" {palettes} of the files are palette TIFFs: the values are the indices they store, and the colormap, "
            "which is how a viewer shows them, is not applied." if palettes else "")
    return (f"the {len(files)} files store these values: " + _some(lines, sep="; ") + f".{look} params.values lists "
            f"every one of them: [{_some(sorted(held))}]. params.foreground lists those that are the labelled "
            "class, 0 too where the objects are stored as 0: the array is 255 on them and 0 on every other pixel "
            "and around a smaller image. The files do not say which side is the objects: the value on the image "
            "borders and on most pixels is usually the background, and the dataset's description or a look at "
            "one picture beside its mask decides")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, key, canvas, alpha = (p.get(k) for k in ("glob", "key", "canvas", "alpha"))
    values, foreground, pictures = (p.get(k) for k in ("values", "foreground", "pictures"))
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if alpha is not None and alpha != "ignore":
        raise ValueError(f"params.alpha is 'ignore' or absent, got {alpha!r}: without it a picture's fourth sample "
                         "is left out where it is 255 on every pixel and raises otherwise")
    for name, given in (("values", values), ("foreground", foreground)):
        if given is not None and not (isinstance(given, list) and all(_whole(v, 0) and v < 65536 for v in given)
                                      and len(set(given)) == len(given)):
            raise ValueError(f"params.{name} must be a list of different whole numbers from 0 to 65535, got "
                             f"{given!r}")
    # where either is empty or absent the listing comes first: both are chosen from it
    if foreground and values and (set(foreground) - set(values) or set(foreground) == set(values)):
        raise ValueError(f"params.foreground {foreground!r} must name some, and not all, of params.values "
                         f"{values!r}: the stored values of the labelled class (0 may be one), which the array "
                         "holds as 255; the pixels of every other listed value are 0")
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
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    zips = [_Zip(url, io) for url in urls]
    for name, given in (("glob", glob), ("pictures", pictures)):
        if (given is not None or name == "glob") and (not isinstance(given, str) or not given):
            offer = "; ".join(f"{z.url}: {_offer(z.infos)}" for z in zips)
            raise ValueError(f"params.{name} must be a member name pattern such as 'images/*.tif', got {given!r}. "
                             f"{offer}")
    by_key = _keyed(zips, glob, rx, "glob")
    order = sorted(by_key, key=_natural)
    files = [by_key[k] for k in order]
    first = files[0].layout()[2]        # the first image's header: the others are checked when they are read
    mask = values is not None or foreground is not None
    if first == RGB and (mask or pictures is not None):
        raise ValueError(f"params.values, params.foreground and params.pictures are for masks, files of one sample "
                         f"a pixel, and {files[0].name} is a colour picture: leave them out to read the pictures, "
                         "or let params.glob choose the masks")
    if first != RGB and alpha is not None:
        raise ValueError(f"params.alpha is for colour pictures, and {files[0].name} is a {first} image")
    if first == PALETTE and not mask:
        raise ValueError(_not_grey(files[0]))
    partners = None
    if pictures is not None:
        theirs = _keyed(zips, pictures, rx, "pictures")
        lone = [by_key[k].info.filename for k in order if k not in theirs]
        bare = [theirs[k].info.filename for k in sorted(theirs, key=_natural) if k not in by_key]
        if lone or bare:
            raise ValueError(
                f"params.glob chooses {len(files)} masks and params.pictures {len(theirs)} pictures, and their keys "
                f"differ: {len(lone)} masks have no picture" + (f" ({_some(lone, 5)})" if lone else "")
                + f", {len(bare)} pictures have no mask" + (f" ({_some(bare, 5)})" if bare else "")
                + ". Both globs must choose the same images, and params.key hold what a mask and its picture share")
        partners = [theirs[k] for k in order]
    if mask and not (values and foreground):
        absent = [n for n, given in (("values", values), ("foreground", foreground)) if not given]
        raise ValueError(f"a mask array needs params.values and params.foreground, and params."
                         f"{' and params.'.join(absent)} {'is' if len(absent) == 1 else 'are'} empty or absent, so "
                         f"every mask was decoded: {_survey(files)}")
    if canvas is not None:
        h, w, _ = files[0].layout()
        if h > canvas[0] or w > canvas[1]:
            raise ValueError(f"{files[0].name}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that holds the largest "
                             "image, or leave params.canvas out and the snippet measures the largest height and "
                             "width itself")
        size, measured = (canvas[0], canvas[1]), False
    else:
        # every image's header, in the order the images lie in their zip: a range-read zip is then read front to back
        sizes = [f.layout() for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))]
        size, measured = (max(s[0] for s in sizes), max(s[1] for s in sizes)), True
    return _Canvas(files, size, RGB if first == RGB else GREY, measured, alpha == "ignore", values if mask else None,
                   foreground, partners)
