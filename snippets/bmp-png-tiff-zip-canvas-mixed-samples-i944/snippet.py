"""Images of differing height and width in one folder of a zip, each a BMP, a PNG or a TIFF by its first bytes
(whatever its name says), grey or RGB, with samples of several types, chosen by glob: one image per z plane on a
canvas, under one sample type the binding states.

A set that mixes formats, grey and colour and sample types along one numbering cannot be told apart by a glob, so
one array holds every file, and two params say how:

- `rgb`: absent, the array is zyx and every file is a grey image (label masks). true, it is zcyx with c = R, G, B:
  an RGB picture gives its three samples and a grey image its one sample in each of the three, as a display shows
  it.
- `dtype`: the sample type of the array (uint8, uint16, uint32, float32 or float64; default the first file's).
  Values are never rescaled, rounded or clipped. A file whose sample type the dtype holds (uint8 in uint16) is
  read as it is. Any other file (int32 or float64 samples in a uint16 array) is checked when it is read: every
  value it stores must be one the dtype holds unchanged, a whole number in its range for an integer type, or the
  read raises with the file's sample type and the range of its values.

An array has one shape, so every plane is a canvas (height, width): an image sits unchanged in the centre of its
plane, at row (H - h) // 2 and column (W - w) // 2, and the rest of the plane is 0. Nothing is cropped or resampled.
Grey and colour arrays place alike, so pictures and their masks of the same sizes pair plane for plane and pixel
for pixel; `pictures` on a mask array checks that they are of the same sizes.

Each url names one zip; `params.glob` picks the images inside it and `params.key` orders them. With
`params.canvas`, open reads the zip's directory and the first file's header, and a file that does not fit the
params raises when it is read. Without it, open reads every file's header: it measures the canvas, and where a
file is colour without `rgb`, or the files are of several sample types without `dtype`, its error lists the files
by format, kind and sample type. No pixel is decoded at open; `read` decodes the images it needs and returns the region it is asked for.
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
BMP = b"BM"
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")     # classic and BigTIFF, either byte order
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
BMP_HEAD = 54               # a BMP's file header (14 bytes) and its BITMAPINFOHEADER (40)
TIFF_HEAD = 1 << 16         # bytes of a TIFF tried first for its tags: they lead the file as most writers lay it out
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "a palette", 4: "grey with alpha", 6: "RGB with alpha"}
GREY, RGB = "grey", "colour"    # what a file is
DTYPES = ("uint8", "uint16", "uint32", "float32", "float64")    # what params.dtype may be
OFFER_MAX = 40              # folders or names listed in an error
READS = ("this snippet reads one image per file, grey (one sample a pixel) or RGB (three): an uncompressed BMP of "
         "24 bits a pixel; a PNG of colour type 0 or 2 with 8 or 16 bits a sample; a TIFF of one page, axes YX with "
         "photometric MINISBLACK or YXS/SYX of 3 samples with photometric RGB, of integer or float samples")
Key = tuple[str, ...]
Layout = tuple[int, int, str, str, str]     # height, width, GREY or RGB, sample type, format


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
        """(height, width, kind, sample type, format) from the file's header; a file this snippet does not read
        raises. A PNG's header is its first 29 bytes and a BMP's its first 54. A TIFF's tags are looked for in its
        first 64 KiB, and where they are not all there (they may follow the pixels) the member is read, and
        inflated, whole."""
        if self._layout is None:
            with self.zip.zf.open(self.info) as member:     # raises for an encrypted member
                head = member.read(BMP_HEAD)
                if head[:8] == PNG:
                    self._layout = _png_layout(head, self.name)
                    return self._layout
                if head[:2] == BMP:
                    self._layout = _bmp_layout(head, self.name)
                    return self._layout
                if head[:4] not in TIFF:
                    raise ValueError(_unknown(head, self.name))
                head += member.read(TIFF_HEAD - len(head))
            try:
                big = head[2:4] in (b"+\x00", b"\x00+")     # where the first page's tags start
                first = struct.unpack_from(("<" if head[:2] == b"II" else ">") + ("Q" if big else "I"), head,
                                           8 if big else 4)[0]
                if first >= len(head):
                    raise EOFError("the tags follow the pixels")
                with tifffile.TiffFile(BytesIO(head), is_ome=False, is_imagej=False) as tif:
                    self._layout = _tiff_layout(tif, self.name)
            except Exception:       # tags or their values past the head: the whole file says what it is
                with _tiff(self.zip.zf.read(self.info), self.name) as tif:
                    self._layout = _tiff_layout(tif, self.name)
        return self._layout

    def pixels(self) -> np.ndarray:
        """The image decoded whole, samples as stored: (height, width) for a grey file, (height, width, 3) for a
        colour one, its samples R, G, B."""
        data = self.zip.zf.read(self.info)      # zipfile inflates the member and checks its CRC
        if data[:8] == PNG:
            layout = _png_layout(data, self.name)
            img = np.asarray(imagecodecs.png_decode(data))
        elif data[:2] == BMP:
            layout = _bmp_layout(data, self.name)
            img = _bmp(data, self.name)
        elif data[:4] in TIFF:
            with _tiff(data, self.name) as tif:
                layout = _tiff_layout(tif, self.name)
                series = tif.series[0]
                img = np.asarray(tif.asarray(series=0))
                if layout[2] == GREY:
                    img = img.reshape(layout[:2])
                else:
                    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
                    img = img.reshape([n for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"])
                    img = img.transpose([axes.index(a) for a in "YXS"])     # separate sample planes (SYX) to YXS
        else:
            raise ValueError(_unknown(data, self.name))
        self._layout = layout
        h, w, kind, dtype, fmt = layout
        # a PNG that names a transparent colour (tRNS) decodes with one sample more than its header says
        if img.shape != ((h, w) if kind == GREY else (h, w, 3)) or img.dtype.name != dtype:
            raise ValueError(f"{self.name}: a {kind} {fmt} of {h}x{w} {dtype} samples by its header decoded as "
                             f"{img.dtype} {img.shape}, which this snippet does not read")
        return img


def _unknown(head: bytes, name: str) -> str:
    return f"{name} is not a BMP, a PNG or a TIFF: its first bytes are {head[:8]!r}; {READS}"


def _png_layout(head: bytes, name: str) -> Layout:
    """A PNG's IHDR: grey or RGB, 8 or 16 bits a sample. Palette, alpha and 1/2/4-bit files raise (the decoder
    turns a palette's indices into colours and rescales low bit depths)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk")
    width, height, bits, colour = struct.unpack_from(">IIBB", head, 16)
    if colour in (0, 2) and bits in (8, 16):
        return height, width, GREY if colour == 0 else RGB, f"uint{bits}", "PNG"
    raise ValueError(f"{name} is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample; "
                     f"{READS}")


def _bmp_layout(head: bytes, name: str) -> Layout:
    """A BMP's headers: uncompressed, 24 bits a pixel. Any other BMP raises and says what the file holds."""
    if len(head) < BMP_HEAD:
        raise ValueError(f"{name}: a BMP of {len(head)} bytes has no complete header")
    size, width, height, planes, bits, compression = struct.unpack_from("<IiiHHI", head, 14)
    if size < 40 or planes != 1 or bits != 24 or compression != 0 or width <= 0 or height == 0:
        raise ValueError(f"{name}: a BMP with a header of {size} bytes, {width}x{height} (width x height), {bits} "
                         f"bits a pixel, compression {compression}; {READS}")
    return abs(height), width, RGB, "uint8", "BMP"


def _bmp(data: bytes, name: str) -> np.ndarray:
    """An uncompressed 24-bit BMP, its header checked by `_bmp_layout`, as (height, width, 3): R, G, B, row 0 the
    top of the picture. The file stores B, G, R per pixel in rows padded to a multiple of 4 bytes, the bottom row
    first when the header's height is positive. Bytes after the pixel data are ignored."""
    offset = struct.unpack_from("<I", data, 10)[0]
    size, width, height = struct.unpack_from("<Iii", data, 14)
    rows, stride = abs(height), (width * 3 + 3) // 4 * 4
    if offset < 14 + size or offset + rows * stride > len(data):
        raise ValueError(f"{name}: BMP pixel data at byte {offset} ({rows} rows of {stride} bytes) does not fit "
                         f"the file's {len(data)} bytes after its {14 + size}-byte header")
    a = np.frombuffer(data, np.uint8, rows * stride, offset).reshape(rows, stride)[:, :width * 3]
    a = a.reshape(rows, width, 3)[:, :, ::-1]           # B, G, R as stored -> R, G, B
    return a[::-1] if height > 0 else a                 # positive height: the file's first row is the bottom one


def _tiff(data: bytes, name: str) -> tifffile.TiffFile:
    """The member's bytes as a TIFF; bytes that start like a TIFF and are none raise with the file's name. The
    first page's tags say what the image is: an OME-XML or ImageJ description is not followed to other files."""
    try:
        return tifffile.TiffFile(BytesIO(data), is_ome=False, is_imagej=False)
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise ValueError(f"{name} starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_layout(tif: tifffile.TiffFile, name: str) -> Layout:
    """A TIFF of one grey plane or one RGB picture; any other TIFF raises and says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise ValueError(f"{name} starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples, sizes = np.dtype(series.dtype), int(page.samplesperpixel), dict(zip(series.axes, series.shape))
    if len(tif.pages) == 1 and len(tif.series) == 1 and dtype.kind in "uif":
        # a ColorMap beside MINISBLACK is ImageJ's display LUT: the samples are intensities, and it is not applied
        if axes == "YX" and int(page.photometric) == 1:
            return int(sizes["Y"]), int(sizes["X"]), GREY, dtype.name, "TIFF"
        if sorted(axes) == sorted("YXS") and int(page.photometric) == 2 and samples == 3:
            return int(sizes["Y"]), int(sizes["X"]), RGB, dtype.name, "TIFF"
    raise ValueError(f"{name}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes "
                     f"{series.axes!r} {tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
                     f"{page.photometric!r}; {READS}")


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

    def __init__(self, files: list[_File], canvas: tuple[int, int], rgb: bool, dtype: np.dtype, measured: bool,
                 pictures: list[_File] | None):
        self._files, self._pictures = files, pictures       # one per z plane
        self._canvas, self._rgb, self._measured = canvas, rgb, measured
        self.axes = "zcyx" if rgb else "zyx"                # z is there for one image too; c is R, G, B
        self.shape = (len(files), 3, *canvas) if rgb else (len(files), *canvas)
        self.dtype = dtype
        self._last: tuple[int, np.ndarray] | None = None    # the last image decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = index[0].ravel(), index[-2].ravel(), index[-1].ravel()
        chans = index[1].ravel() if self._rgb else None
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
            elif block.ndim == 2:           # a grey image in an RGB array: its one sample is R, G and B
                out[i, :, ys, xs] = block
            elif chans.size:
                out[i, :, ys, xs] = block[:, :, chans].transpose(2, 0, 1)
        return out.reshape(tuple(n for axis in index for n in axis.shape))

    def _image(self, k: int) -> np.ndarray:
        """Image k decoded whole, checked and in the array's sample type: (h, w) of a grey file, (h, w, 3) of a
        colour one."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        file = self._files[k]
        img = file.pixels()
        (h, w), (H, W) = img.shape[:2], self._canvas
        _fits(file, file.layout(), self._rgb)
        if h > H or w > W:
            hint = ("the file changed since open" if self._measured else
                    "nothing is cropped, so give a canvas that holds the largest image, or leave params.canvas out "
                    "and the snippet measures the largest height and width itself")
            raise ValueError(f"{file.name}: the image is {h}x{w} (height x width), larger than the canvas {H}x{W}; "
                             f"{hint}")
        if self._pictures is not None:
            picture = self._pictures[k]
            ph, pw = picture.layout()[:2]
            if (ph, pw) != (h, w):
                raise ValueError(f"{file.name} is {h}x{w} (height x width) and its picture {picture.name} is "
                                 f"{ph}x{pw}: each would sit in the centre of its plane by itself, and the files "
                                 "do not say how a mask of another size lies on its picture")
        img = self._held(file, img)
        self._last = (k, img)
        return img

    def _held(self, file: _File, img: np.ndarray) -> np.ndarray:
        """The image in the array's sample type, every value unchanged; a file with a value the type does not
        hold raises."""
        if not _keeps(img, self.dtype):
            fit = [d for d in DTYPES if _keeps(img, np.dtype(d))]
            raise ValueError(f"{file.name} stores {img.dtype} samples from {img.min():g} to {img.max():g}, which "
                             f"the array's {self.dtype.name} does not hold unchanged, and nothing is rescaled, "
                             f"rounded or clipped. Of the choices of params.dtype, {', '.join(fit)} hold this "
                             "file's values; the array needs one that holds every file's")
        return img.astype(self.dtype, copy=False)


def _keeps(img: np.ndarray, dtype: np.dtype) -> bool:
    """Whether `dtype` holds every value of an image unchanged: by its sample type, or else by its values."""
    if np.can_cast(img.dtype, dtype, "safe"):
        return True
    if dtype.kind == "u":       # whole numbers in range; a nan compares false
        return (bool(img.min() >= 0 and img.max() <= np.iinfo(dtype).max)
                and (img.dtype.kind != "f" or bool((img == np.rint(img)).all())))
    with np.errstate(over="ignore", invalid="ignore"):      # float32 of float64 or 32-bit integer samples
        return np.array_equal(img.astype(dtype).astype(img.dtype), img, equal_nan=True)


def _fits(file: _File, layout: Layout, rgb: bool) -> None:
    """Raise for a colour file in an array of grey images."""
    h, w, kind, sample, fmt = layout
    if kind == RGB and not rgb:
        raise ValueError(f"{file.name} is a colour {fmt} ({h}x{w}, {sample}) and the array is zyx, grey images "
                         "only. params.rgb true reads the array as zcyx with c = R, G, B: a colour file gives its "
                         "three samples, and a grey file its one sample in each of the three")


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


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _survey(files: list[_File], layouts: list[Layout]) -> str:
    """What the files are, by format, kind and sample type, with the number of each and the first of them."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for f, (_, _, kind, sample, fmt) in zip(files, layouts):
        groups.setdefault((fmt, kind, sample), []).append(f.info.filename.rpartition("/")[2])
    return (f"the {len(files)} files are: "
            + "; ".join(f"{len(names)} {fmt} {kind} {sample} (the first is {names[0]})"
                        for (fmt, kind, sample), names in sorted(groups.items())))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, key, canvas, rgb, dtype, pictures = (p.get(k) for k in ("glob", "key", "canvas", "rgb", "dtype", "pictures"))
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the images, and params.glob the images inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if rgb is not None and not isinstance(rgb, bool):
        raise ValueError(f"params.rgb is true or absent, got {rgb!r}: true reads the array as zcyx with c = R, G, B, "
                         "a grey file's one sample in each of the three; absent, the array is zyx of grey files")
    if dtype is not None and dtype not in DTYPES:
        raise ValueError(f"params.dtype must be one of {', '.join(DTYPES)}, got {dtype!r}: the sample type of the "
                         "array, one that holds the samples of every file unchanged (default: the first file's)")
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
            raise ValueError(f"params.{name} must be a member name pattern such as 'images/cell_*', got {given!r}. "
                             f"{offer}")
    by_key = _keyed(zips, glob, rx, "glob")
    order = sorted(by_key, key=_natural)
    files = [by_key[k] for k in order]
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
    first = files[0].layout()           # the first image's header
    held = np.dtype(dtype if dtype is not None else first[3])
    if held.name not in DTYPES:
        raise ValueError(f"{files[0].name} stores {first[3]} samples, which is not a sample type of this snippet's "
                         f"arrays: give params.dtype, one of {', '.join(DTYPES)}, that holds the values of every "
                         "file; a file with a value it does not hold raises when it is read")
    if canvas is not None:              # the other files are checked when they are read
        _fits(files[0], first, rgb is True)
        if first[0] > canvas[0] or first[1] > canvas[1]:
            raise ValueError(f"{files[0].name}: the image is {first[0]}x{first[1]} (height x width), larger than "
                             f"params.canvas {canvas[0]}x{canvas[1]}; nothing is cropped, so give a canvas that "
                             "holds the largest image, or leave params.canvas out and the snippet measures the "
                             "largest height and width itself")
        return _Canvas(files, (canvas[0], canvas[1]), rgb is True, held, False, partners)
    # every image's header, in the order the images lie in their zip: a range-read zip is then read front to back
    at = {id(f): f.layout() for f in sorted(files, key=lambda f: (urls.index(f.zip.url), f.info.header_offset))}
    layouts = [at[id(f)] for f in files]
    for f, layout in zip(files, layouts):
        try:
            _fits(f, layout, rgb is True)
        except ValueError as e:
            raise ValueError(f"{e}. Every header was read: {_survey(files, layouts)}") from None
        if dtype is None and not np.can_cast(np.dtype(layout[3]), held, "safe"):
            raise ValueError(f"{f.name} stores {layout[3]} samples and the first file ({files[0].name}), whose "
                             f"sample type the array takes without params.dtype, {first[3]}. Give params.dtype, one "
                             f"of {', '.join(DTYPES)}: a type that holds the values of every file. A file of "
                             "another sample type is checked when it is read and raises on a value the dtype does "
                             f"not hold unchanged. Every header was read: {_survey(files, layouts)}")
    size = (max(s[0] for s in layouts), max(s[1] for s in layouts))
    return _Canvas(files, size, rgb is True, held, True, partners)
