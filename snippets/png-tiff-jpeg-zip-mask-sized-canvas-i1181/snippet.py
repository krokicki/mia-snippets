"""Grey 8 bit pictures of differing height and width, stored as PNG, TIFF or JPEG whatever their names say, chosen by
glob from the members of a zip, and the binary mask file of each: one picture per z plane (`zyx`, uint8), read as
the pictures (`array: pictures`) or as their masks (`array: masks`) on the same planes.

A file is a PNG, a TIFF or a JPEG by its first bytes, never by its name: a TIFF named `.png` is read as the TIFF it
is. A picture's mask is the member whose name is the picture's with one piece of text replaced (`masks: [old,
new]`). A picture stored with colour samples (an RGB PNG, a three-component JPEG, an RGB TIFF) is read where its R,
G and B are equal on every pixel, as that one value; a mask is 255 where its value is at least `threshold` (128
unless given) and 0 elsewhere.

An array has one shape, so every plane is `params.canvas` (height, width). A file's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given; always 0 in a mask). Nothing is cropped or resampled.

`open_array` reads each zip's directory and the header of every MASK, and of no picture: a picture is as high and
wide as its mask, masks are small and lie together in a zip, and a folder of them is one request where the
pictures' headers are one request each (and a TIFF's header may follow its pixels). So the sizes are known at open
from a few requests: a missing or too small canvas raises there with the sizes of the whole set, pictures larger
than the canvas can be left out (`skip_larger`) and pictures that fit a smaller size left to another array
(`skip_fitting`), which binds one glob as size classes. `read` inflates and decodes the files of the planes it is
asked for; a picture that is not as high and wide as its mask raises there, as does one that is not a grey 8 bit
picture.
"""
import re
import struct
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

JPEG, TIFF, PNG = "JPEG", "TIFF", "PNG"
# what a file's first bytes say it is; TIFF is classic or BigTIFF, of either byte order
MAGIC = ((b"\xff\xd8", JPEG), (b"II*\x00", TIFF), (b"MM\x00*", TIFF), (b"II+\x00", TIFF), (b"MM\x00+", TIFF),
         (b"\x89PNG\r\n\x1a\n", PNG))
# the JPEG frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # JPEG markers with no length field: TEM, RSTn, SOI
PNG_HEAD = 29               # a PNG's signature (8 bytes) and its IHDR chunk up to the interlace byte
PNG_COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
HEAD = 4096                 # bytes of a mask read for its header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 20                 # files an error lists
FOLDERS = 30                # folders an error lists
FULL = 255                  # foreground in a mask plane, and an opaque alpha
ARRAYS = ("pictures", "masks")

Size = tuple[int, int]      # (height, width)


class _NotRead(ValueError):
    """A file that is not a picture or a mask this snippet reads; the message says what the file is."""


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    zip in the raw cache, one fetched whole) is read as it is and holds nothing."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""
        try:
            f.fileno()
            self._on_disk = True
        except OSError:         # io's range file has no descriptor
            self._on_disk = False

    def hold(self, start: int, end: int) -> None:
        if not self._on_disk:
            self._f.seek(start)
            self._start, self._run = start, self._f.read(end - start)      # short at the end of the zip

    def drop(self) -> None:
        self._run = b""

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._f.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._f.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        k = self._f.tell() - self._start
        if 0 <= k and 0 <= n and k + n <= len(self._run):
            self._f.seek(n, 1)
            return self._run[k:k + n]
        return self._f.read(n)


class _Zip:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip; `io` reads a zip that is in the raw cache in place) and fetched whole when it cannot (a deflated
    member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:                    # a server that ignores Range says so at the first read, of the zip's directory
            self.file = _Held(io.open(url))
            self.zip = ZipFile(self.file)       # zipfile needs seek, tell and read of its file, no more
        except NeedsFetch:
            self.file = _Held(open(io.fetch(url), "rb"))
            self.zip = ZipFile(self.file)

    def span(self, info: ZipInfo, data: int) -> tuple[int, int]:
        """The bytes of the zip that hold `info`'s local header and the first `data` bytes of its data."""
        return info.header_offset, info.header_offset + 30 + len(info.filename.encode()) + SLACK + data

    def runs(self, infos: list[ZipInfo], data: int | None) -> Iterator[ZipInfo]:
        """`infos` in the order they lie in the zip, each given while the bytes that hold its local header and the
        first `data` bytes of its data (None: all of it) are held. Read by range, members that lie close together
        are read in one piece: a request for a long run is cheaper than one per member, and small members stored
        one after another (the masks of a folder) cost their part of the zip either way."""
        order = sorted(infos, key=lambda i: i.header_offset)
        spans = [self.span(i, i.compress_size if data is None else min(data, i.compress_size)) for i in order]
        k = 0
        try:
            while k < len(order):
                start, end = spans[k]
                j = k + 1
                while j < len(order) and spans[j][0] - end < GAP and spans[j][1] - start <= RUN:
                    end, j = max(end, spans[j][1]), j + 1
                self.file.hold(start, end)
                yield from order[k:j]
                k = j
        finally:
            self.file.drop()

    def read(self, info: ZipInfo) -> bytes:
        """A member whole: its bytes in the zip in one read, inflated, its length and CRC checked by zipfile."""
        self.file.hold(*self.span(info, info.compress_size))
        try:
            return self.zip.read(info)
        finally:
            self.file.drop()


class Plane(NamedTuple):
    """One z plane: a picture, its mask, and what the mask's header states."""
    archive: _Zip
    picture: ZipInfo
    mask: ZipInfo
    kind: str               # the mask's format: PNG, TIFF or JPEG, by its first bytes
    h: int                  # the mask's height and width, which are its picture's
    w: int

    def name(self, of_mask: bool) -> str:
        return f"{self.archive.url}::{(self.mask if of_mask else self.picture).filename}"


def _kind(head: bytes) -> str | None:
    return next((kind for magic, kind in MAGIC if head.startswith(magic)), None)


def _jpeg_header(head: bytes) -> Size | None:
    """(height, width) from a JPEG's frame header (SOFn), walking the segments before it; None when `head`, the
    start of the file, ends before the header does. Nothing is decoded."""
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise _NotRead(f"starts like a JPEG but has no marker at byte {pos} (found {head[pos:pos + 2]!r})")
        marker = head[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in SOF:             # FF Cn, length (2), precision (1), height (2), width (2), components (1)
            if pos + 10 > len(head):
                return None
            bits, n = head[pos + 4], head[pos + 9]
            h, w = int.from_bytes(head[pos + 5:pos + 7], "big"), int.from_bytes(head[pos + 7:pos + 9], "big")
            if h == 0 or w == 0:        # height 0 means a DNL segment after the first scan gives it
                raise _NotRead(f"is a JPEG whose frame header gives {h}x{w} (height x width); a height that is "
                               "defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise _NotRead(f"is a {bits} bit JPEG with {n} components; this snippet reads 8 bit JPEGs with "
                               "one component (grey) or three")
            return h, w
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise _NotRead("is a JPEG with no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _png_header(head: bytes, mask: bool) -> Size:
    """(height, width) from a PNG's IHDR: a grey or RGB PNG, with alpha or without, of 8 bits a sample (a grey
    mask also of 1, 2 or 4)."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise _NotRead("is a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour not in (0, 2, 4, 6) or not (bits == 8 or (mask and colour == 0 and bits < 8)) or not height or not width:
        raise _NotRead(f"is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample, "
                       f"{height}x{width} (height x width); this snippet reads grey and RGB PNGs of 8 bits a "
                       "sample, with alpha or without, and grey masks of 1, 2 or 4 bits: no palette, no 16 bit")
    return height, width


def _tiff(data: bytes) -> tifffile.TiffFile:
    """A member's bytes as a TIFF."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_header(tif: tifffile.TiffFile) -> Size:
    """(height, width) of a TIFF that holds one picture of 8 bits a sample: grey (min-is-black, 1 sample a pixel,
    or 2 with alpha) or RGB (3 samples, or 4 with alpha); any other TIFF raises and says what the file holds. A
    TIFF's tags may follow its pixels, so this takes the file whole."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise _NotRead("starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples, photometric = np.dtype(series.dtype), int(page.samplesperpixel), int(page.photometric)
    what = (f"is a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes {series.axes!r} "
            f"{tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
            f"{getattr(page.photometric, 'name', page.photometric)}")
    if len(tif.pages) != 1 or len(tif.series) != 1 or sorted(axes) != sorted("YXS" if samples > 1 else "YX"):
        raise _NotRead(f"{what}; this snippet reads one picture per file, a single page with axes YX, or YXS (SYX: "
                       "the samples in separate planes)")
    if dtype != np.uint8 or (photometric, samples) not in ((1, 1), (1, 2), (2, 3), (2, 4)):
        raise _NotRead(f"{what}; this snippet reads TIFFs of 8 bits a sample that are grey (photometric "
                       "MINISBLACK, 1 sample a pixel, or 2 with alpha) or RGB (3 samples a pixel, or 4 with alpha)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"])


def _measure(z: _Zip, infos: list[ZipInfo]) -> tuple[dict[str, tuple[str, int, int]], dict[str, str]]:
    """By member name, the (format, height, width) that each mask's first bytes and header state; and what each
    member is that is no mask this snippet reads. A PNG's and a JPEG's header are in the first HEAD bytes (a JPEG
    whose frame header lies later, behind an EXIF block or a colour profile, is read whole); a TIFF is read
    whole, as its tags may follow its pixels."""
    stated: dict[str, tuple[str, int, int]] = {}
    refused: dict[str, str] = {}

    def state(info: ZipInfo, data: bytes, whole: bool) -> bool:
        """Notes what `data`, the start of the member or all of it, says the member is; False when it takes the
        whole member to say."""
        kind = _kind(data)
        try:
            if kind is None:
                raise _NotRead(f"is not a PNG, a TIFF or a JPEG: its first bytes are {data[:8]!r}")
            if kind == TIFF:
                if not whole:
                    return False
                with _tiff(data) as tif:
                    size = _tiff_header(tif)
            elif kind == PNG:
                size = _png_header(data, True)
            else:
                found = _jpeg_header(data)
                if found is None and not whole:
                    return False
                if found is None:
                    raise _NotRead(f"is a JPEG that ends after {len(data)} bytes, before a frame header (SOF)")
                size = found
            stated[info.filename] = (kind, *size)
        except _NotRead as e:
            refused[info.filename] = str(e)
        return True

    readable = []
    for info in infos:
        if why := _unreadable(info):
            refused[info.filename] = why
        else:
            readable.append(info)
    later = []
    for info in z.runs(readable, HEAD):
        with z.zip.open(info) as member:    # zipfile reads the local header and inflates no more than it is asked
            head = member.read(HEAD)
        if not state(info, head, info.file_size <= HEAD):
            later.append(info)
    for info in z.runs(later, None):
        state(info, z.zip.read(info), True)     # inflated whole, its length and CRC checked
    return stated, refused


def _unreadable(info: ZipInfo) -> str | None:
    """Why a member cannot be taken out of its zip, if it cannot."""
    if info.flag_bits & 1:
        return "is encrypted"
    if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        return f"is compressed by zip method {info.compress_type}; this snippet reads stored and deflated members"
    return None


def _decoded(plane: Plane, of_mask: bool) -> np.ndarray:
    """The plane's picture, or its mask, decoded whole to one value a pixel: (height, width) uint8. A file with
    colour samples is read where R, G and B are equal on every pixel, and one with alpha where it is opaque on
    every pixel; any other raises and says what the file holds."""
    info, name = (plane.mask if of_mask else plane.picture), plane.name(of_mask)
    if why := _unreadable(info):
        raise ValueError(f"{name} {why}")
    data = plane.archive.read(info)
    kind = _kind(data)
    try:
        if kind is None:
            raise _NotRead(f"is not a PNG, a TIFF or a JPEG: its first bytes are {data[:8]!r}")
        if kind == JPEG:
            if _jpeg_header(data) is None:
                raise _NotRead(f"is a JPEG that ends after {len(data)} bytes, before a frame header (SOF)")
            img = np.asarray(imagecodecs.jpeg_decode(data))
        elif kind == PNG:       # a PNG that names a transparent colour (tRNS) is decoded with an alpha sample
            _png_header(data, of_mask)
            img = np.asarray(imagecodecs.png_decode(data))
        else:
            with _tiff(data) as tif:
                _tiff_header(tif)
                series = tif.series[0]
                img = np.asarray(tif.asarray(series=0))
                kept = [(a, n) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
                img = img.reshape([n for _, n in kept])
                axes = "".join(a for a, _ in kept)      # separate planes: SYX
                img = img.transpose([axes.index(a) for a in ("YXS" if "S" in axes else "YX")])
    except _NotRead as e:
        raise ValueError(f"{name} {e}") from e
    except MemoryError:
        raise
    except Exception as e:      # whatever a decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a {kind} by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if img.dtype != np.uint8 or img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] not in (1, 2, 3, 4)):
        raise ValueError(f"{name}: a {kind} decoded as {img.dtype} {img.shape}; this snippet reads 8 bit samples, "
                         "1 to 4 a pixel")
    if img.shape[:2] != (plane.h, plane.w):
        if of_mask:
            raise ValueError(f"{name}: decoded as {img.shape[0]}x{img.shape[1]} (height x width), but its header "
                             f"gave {plane.h}x{plane.w} at open")
        raise ValueError(f"{name} is {img.shape[0]}x{img.shape[1]} (height x width), but its mask "
                         f"{plane.mask.filename} is {plane.h}x{plane.w}. This snippet takes a picture's size from "
                         "its mask at open, and reads no picture's header there: a pair of two sizes is not on one "
                         "grid, and no array of this snippet holds it. Leave the picture out with a params.glob "
                         "that does not match it")
    if img.ndim == 2:
        return img
    samples = img.shape[2]
    if samples in (2, 4):       # grey with alpha, RGB with alpha
        alpha = img[:, :, -1]
        clear = alpha != FULL
        if clear.any():
            raise ValueError(f"{name}: {int(clear.sum())} of its {alpha.size} pixels ({clear.mean():.2%}) are not "
                             f"opaque: its alpha is {int(alpha.min())}..{int(alpha.max())} "
                             f"({int((alpha == 0).sum())} pixels are 0). This snippet reads a file with alpha only "
                             "where it is 255 on every pixel: the file does not say what a transparent pixel is "
                             + ("(background, or not annotated)" if of_mask else "in a grey picture"))
    if samples >= 3:
        r, g, b = img[:, :, 0], img[:, :, 1], img[:, :, 2]
        differ = (r != g) | (g != b)
        if differ.any():
            rgb = img[:, :, :3][differ]
            spread = int((rgb.max(axis=1).astype(np.int16) - rgb.min(axis=1)).max())
            raise ValueError(f"{name}: a {kind} with colour samples, and R, G and B differ on {int(differ.sum())} "
                             f"of its {differ.size} pixels ({differ.mean():.2%}), by up to {spread}; e.g. "
                             f"{tuple(int(v) for v in rgb[0])}. This snippet reads a file with colour samples "
                             "only where the three are equal on every pixel, as that one value: "
                             + ("colours that stand for classes are another snippet's" if of_mask else
                                "it returns grey pictures and mixes no colours into one"))
    return img[:, :, 0]


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension (as
    written: a pattern is matched with the case of its letters) and a first file. Where there are more than
    FOLDERS folders, their names are written `*` from the deepest level up until the list is that short; the last
    level of the deepest folders keeps its name, as it is what tells pictures from masks (`set/*/image/` and
    `set/*/label/` for the folders of `set`)."""
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    depth = max((n.count("/") for n in names), default=0)
    found: dict[tuple[str, ...], tuple[Counter, set[str], str]] = {}
    for wild in range(depth, -1, -1):       # the folder levels from `wild` on are written *
        found = {}
        for n in names:
            *folder, file = n.split("/")
            key = tuple(part if level < wild or level == depth - 1 else "*" for level, part in enumerate(folder))
            exts, folders, _ = found.setdefault(key, (Counter(), set(), n))
            exts["." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
            folders.add("/".join(folder))
        if len(found) <= FOLDERS:
            break
    lines = []
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    for key, (exts, folders, first) in sorted(found.items(), key=lambda kv: (kv[0][:1] == ("__MACOSX",), kv[0])):
        files = ", ".join(f"{n} {ext}" for ext, n in exts.most_common(8))
        lines.append(f"{'/'.join(key) + '/' if key else '(top level)'} ({files}"
                     f"{f' in {len(folders)} folders' * (len(folders) > 1)}; e.g. {first})")
    return "; ".join(lines[:FOLDERS]) + (f"; ... ({len(lines)} folders)" if len(lines) > FOLDERS else "")


def _fill_share(planes: list[Plane], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `planes` its planes on `canvas`."""
    return f"{1 - sum(p.h * p.w for p in planes) / (len(planes) * canvas[0] * canvas[1]):.0%}"


def _sizes(planes: list[Plane]) -> str:
    """What the pairs offer a canvas: the formats of their masks, their sizes with the number of pairs of each and
    a first picture, and the smallest canvas that holds them all with its share of fill."""
    kinds = ", ".join(f"{n} {kind}" for kind, n in sorted(Counter(p.kind for p in planes).items()))
    sizes = Counter((p.h, p.w) for p in planes)
    first = {}
    for p in planes:
        first.setdefault((p.h, p.w), p.picture.filename)
    listed = ", ".join(f"[{h}, {w}] {n} (e.g. {first[h, w]})" for (h, w), n in sorted(sizes.items())[:LISTED])
    H, W = max(p.h for p in planes), max(p.w for p in planes)
    return (f"the {len(planes)} pictures with a mask have, by their masks' headers ({kinds} by their first bytes), "
            f"{len(sizes)} [height, width]: {listed}" + (", ..." if len(sizes) > LISTED else "")
            + f". The smallest canvas that holds them all is canvas: [{H}, {W}], of which "
            f"{_fill_share(planes, (H, W))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without a picture: where the share of fill is high, "
           "bind one array per size, or group of sizes, instead: canvas: [H, W], skip_larger: true for the pictures "
           "that fit [H, W]; canvas: [H2, W2], skip_fitting: [H, W] for the larger ones, with skip_larger: true "
           "too where a still larger class follows. Each picture is then in exactly one array")


class _Planes:
    """One file per z plane, each in the centre of a canvas of `fill`: the pictures, or (`threshold` given) their
    masks as 0 and 255. A file is decoded when a region that meets it is read; the last one decoded is kept, so
    the patches of one plane cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the file costs decoding it whole
    voxel_size_nm = None        # the files of one array need not share a pixel size, and most state none or a
                                # print resolution

    def __init__(self, planes: list[Plane], canvas: Size, fill: int, threshold: int | None):
        self._planes, self._canvas, self._fill, self._threshold = planes, canvas, fill, threshold
        self.shape = (len(planes), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], y, x)       # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), plane = self._canvas, self._planes[k]
        top, left = (H - plane.h) // 2, (W - plane.w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]       # the rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + plane.h), (cols >= left) & (cols < left + plane.w)
        out = np.full((len(rows), len(cols)), self._fill, self.dtype)
        if on_y.any() and on_x.any():
            out[np.ix_(on_y, on_x)] = self._file(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (ys, xs))]

    def _file(self, k: int) -> np.ndarray:
        """File k decoded, (h, w): the picture's values, or the mask as 0 and 255."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the file kept is let go before the next is decoded
            values = _decoded(self._planes[k], self._threshold is not None)
            if self._threshold is not None:
                values = np.where(values >= self._threshold, FULL, 0).astype(self.dtype)
            self._last = (k, values)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _natural(name: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a member name: folder by folder, digit runs comparing as numbers (9.png before 10.png) and
    before any other text; names that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in name.split("/")], name


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    array, glob, masks, canvas = p.get("array"), p.get("glob"), p.get("masks"), p.get("canvas")
    fill, threshold, count, unpaired = p.get("fill"), p.get("threshold"), p.get("count"), p.get("unpaired")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if array not in ARRAYS:
        raise ValueError(f"params.array must be 'pictures' (the files that params.glob chooses) or 'masks' (the "
                         f"mask file of each of them, as 0 and 255), got {array!r}. A raw and its label take the "
                         "same urls, glob, masks and size params, and differ in this one")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/image/*.png', got {glob!r}")
    if masks is not None and not (isinstance(masks, list) and len(masks) == 2
                                  and all(isinstance(m, str) for m in masks) and masks[0] and masks[0] != masks[1]):
        raise ValueError("params.masks must be [old, new], two different pieces of text, the first not empty: a "
                         "picture's mask is the member whose name is the picture's with `old` replaced by `new`, "
                         f"e.g. ['/image/', '/label/']; got {masks!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if fill is not None and (not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= FULL):
        raise ValueError(f"params.fill must be a whole number from 0 to {FULL}, got {fill!r}")
    if fill is not None and array == "masks":
        raise ValueError("params.fill is for array: pictures; a mask's plane is 0, background, outside the mask")
    if threshold is not None and (not isinstance(threshold, int) or isinstance(threshold, bool)
                                  or not 1 <= threshold <= FULL):
        raise ValueError(f"params.threshold must be a whole number from 1 to {FULL}: a mask pixel is foreground "
                         f"when its value is at least this (128 when absent; 1 makes every nonzero pixel "
                         f"foreground); got {threshold!r}")
    if threshold is not None and array == "pictures":
        raise ValueError("params.threshold is for array: masks; the pictures are returned as stored")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if unpaired is not None and unpaired != "skip":
        raise ValueError(f"params.unpaired is 'skip' or absent, got {unpaired!r}: without it a picture that has "
                         "no mask makes open fail, with 'skip' it is left out of both arrays")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures and their masks, and params.glob "
                         "the pictures inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Plane] = []
    matched, alone = 0, []      # the pictures the glob chooses, and those of them without a mask
    for url in urls:
        z = _Zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the pictures, such as "
                             "'set/image/*.png' (the letters of a pattern match in their own case only; `*` also "
                             f"crosses `/`); {url} has {_folders(z.zip)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        members = {i.filename: i for i in z.zip.infolist() if not i.is_dir()}
        pictures = sorted((n for n in members if fnmatchcase(n, glob)), key=_natural)
        if not pictures:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z.zip)}")
        if masks is None:
            raise ValueError("params.masks is required, for the pictures and for the masks: [old, new], two pieces "
                             "of text. A picture's mask is the member whose name is the picture's with `old` "
                             "replaced by `new`, e.g. ['/image/', '/label/']. The pictures' sizes are read from "
                             f"their masks' headers. params.glob chooses {len(pictures)} files of {url}, the "
                             f"first {pictures[0]}; the zip has {_folders(z.zip)}")
        old, new = masks
        odd = [n for n in pictures if n.count(old) != 1]
        if odd:
            raise ValueError(f"params.masks {masks!r}: {old!r} must occur exactly once in a picture's member name, "
                             f"and occurs {odd[0].count(old)} times in {odd[0]}"
                             + (f" (and not once in {len(odd) - 1} more)" if len(odd) > 1 else ""))
        pairs = [(n, n.replace(old, new)) for n in pictures]
        matched += len(pairs)
        alone += [f"{n} (no member {m})" for n, m in pairs if m not in members]
        pairs = [(n, m) for n, m in pairs if m in members]
        stated, refused = _measure(z, [members[m] for _, m in pairs])
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(pairs)} masks of {url} that params.glob and params.masks choose, "
                             f"{len(refused)} are not masks this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". A file is a PNG, a TIFF or a JPEG by its first bytes, whatever its name. Choose "
                             "a params.glob that does not match their pictures (a macOS sidecar ._<name> is "
                             "avoided by a pattern for the first character, image/[0-9]*.png)")
        found += [Plane(z, members[n], members[m], *stated[m]) for n, m in pairs]

    if not found:
        raise ValueError(f"none of the {matched} files that params.glob chooses has a mask by params.masks "
                         f"{masks!r}: {'; '.join(alone[:LISTED])}" + ("; ..." if len(alone) > LISTED else ""))
    if alone and unpaired != "skip":
        raise ValueError(f"{len(alone)} of the {matched} files that params.glob chooses have no mask by "
                         f"params.masks {masks!r}: {'; '.join(alone[:LISTED])}"
                         + ("; ..." if len(alone) > LISTED else "")
                         + ". Choose a params.glob that does not match them, or give unpaired: skip, which leaves "
                         "a picture without a mask out of both arrays")
    rest = found
    left = f"; {len(alone)} of the {matched} files have no mask and are left out (unpaired: skip)" if alone else ""
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left += f"; {len(found) - len(rest)} of the {len(found)} fit params.skip_fitting {fitting} and are left out"
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}. "
                         f"Pictures larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name(False)} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob, params.masks and the size params "
                         f"choose {len(chosen)} pictures (of {matched} the glob matches{left}; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    if array == "masks":
        return _Planes(chosen, (H, W), 0, 128 if threshold is None else threshold)
    return _Planes(chosen, (H, W), fill or 0, None)
