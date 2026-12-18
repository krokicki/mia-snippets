"""Colour 8 bit pictures of differing height and width, stored as JPEG, TIFF or PNG whatever their names say, chosen
by glob from the members of a zip: one picture per z plane with red, green and blue as the c axis (`zcyx`, uint8).

A file is a JPEG, a TIFF or a PNG by its first bytes, never by its name: a TIFF named `.jpg` is read as the TIFF it
is, beside the JPEGs of its folder. The planes are ordered by the whole member name, folder included, so the files
of many folders are one array although `Figura1.TIF` is in each of them.

An array has one shape, so every plane is `params.canvas` (height, width). A picture's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

`open_array` reads each zip's directory and the header of every picture the glob chooses, so the formats, heights
and widths are known before any pixel is decoded: a missing or too small canvas raises there with the sizes of the
whole set, counted by size class, and every file that is not a picture this snippet reads is named in one error.
Pictures larger than the canvas can be left out (`skip_larger`) and pictures that fit a smaller size left to another
array (`skip_fitting`), which binds one glob as size classes: every picture in exactly one array, on a plane it
fills a good part of. `read` inflates and decodes the files of the planes it is asked for, and none for a region
that lies on the fill.

A fourth sample (alpha, of a TIFF or a PNG) is never returned. It is left out where it is 255 on every pixel of the
picture; a picture with other alpha values raises at read, until the binding says `alpha: ignore`.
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
EXTRA = {0: "unspecified", 1: "associated (premultiplied) alpha", 2: "unassociated alpha"}     # TIFF ExtraSamples
HEAD = 4096                 # bytes of a member read for its header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LISTED = 20                 # folders, or files, an error lists

Size = tuple[int, int]      # (height, width)


class _NotRead(ValueError):
    """A file that is not a picture this snippet reads; the message says what the file is."""


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    of a file it reads by range from 1 MiB blocks, so the many small reads that zipfile makes of a member are
    answered from one read of the run they lie in; a read outside the run goes to the file. A file on disk (a
    staged zip, one in the raw cache) is read as it is and holds nothing."""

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
    """The zip at `url` and the file it is read through: staged whole when the binding asks for it, else by range
    when it can be (a plain URL, a stored member of an outer zip; `io` reads a zip that is in the raw cache in
    place) and staged whole when it cannot (a deflated member of an outer zip, a server without Range)."""

    def __init__(self, url: str, io: IO, staged: bool):
        self.url = url
        try:                    # a server that ignores Range says so at the first read, of the zip's directory
            self.file = _Held(open(io.fetch(url), "rb") if staged else io.open(url))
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
        one after another cost their part of the zip either way."""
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


class Picture(NamedTuple):
    """One z plane: a member of a zip and what its header states."""
    archive: _Zip
    info: ZipInfo
    kind: str               # JPEG, TIFF or PNG, by the file's first bytes
    h: int
    w: int
    samples: int            # a pixel's samples as the header states them: 1 (a grey JPEG), 3 or 4

    @property
    def member(self) -> str:
        return self.info.filename

    @property
    def name(self) -> str:
        return f"{self.archive.url}::{self.info.filename}"


def _kind(head: bytes) -> str | None:
    return next((kind for magic, kind in MAGIC if head.startswith(magic)), None)


def _jpeg_header(head: bytes) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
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
                               "three components (colour) or one (grey, given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise _NotRead("is a JPEG with no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _png_header(head: bytes) -> tuple[int, int, int]:
    """(height, width, samples) from a PNG's IHDR, for an RGB picture of 8 bits a sample, with alpha or without."""
    if len(head) < PNG_HEAD or head[12:16] != b"IHDR":
        raise _NotRead("is a PNG without an IHDR chunk")
    width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    bits, colour = head[24], head[25]
    if colour not in (2, 6) or bits != 8 or not height or not width:
        raise _NotRead(f"is a PNG of {PNG_COLOURS.get(colour, f'colour type {colour}')}, {bits} bits a sample, "
                       f"{height}x{width} (height x width); this snippet reads RGB pictures of 8 bits a sample, "
                       "with alpha or without (PNG colour types 2 and 6)")
    return height, width, 3 if colour == 2 else 4


def _tiff(data: bytes) -> tifffile.TiffFile:
    """A member's bytes as a TIFF."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_header(tif: tifffile.TiffFile) -> tuple[int, int, int]:
    """(height, width, samples) of a TIFF that holds one RGB picture of 8 bits a sample, 3 or 4 samples a pixel;
    any other TIFF raises and says what the file holds. A TIFF's tags may follow its pixels, so this takes the
    file whole."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise _NotRead("starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples = np.dtype(series.dtype), int(page.samplesperpixel)
    what = (f"is a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes {series.axes!r} "
            f"{tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
            f"{getattr(page.photometric, 'name', page.photometric)}")
    if len(tif.pages) != 1 or len(tif.series) != 1 or sorted(axes) != sorted("YXS"):
        raise _NotRead(f"{what}; this snippet reads one colour picture per file, a single page with axes YXS (or "
                       "SYX, the samples in separate planes)")
    if dtype != np.uint8 or int(page.photometric) != 2 or samples not in (3, 4):
        raise _NotRead(f"{what}; this snippet reads RGB pictures of 8 bits a sample only (photometric RGB, 3 "
                       "samples a pixel, or 4 with alpha)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"]), samples


def _measure(z: _Zip, infos: list[ZipInfo]) -> tuple[list[Picture], dict[str, str]]:
    """Each member as a picture, with the format its first bytes say and the (height, width, samples) of its
    header; and, by member name, what each member is that is no picture this snippet reads. A JPEG's and a PNG's
    header are in the first HEAD bytes (a JPEG whose frame header lies later, behind an EXIF block or a colour
    profile, is read whole); a TIFF is read whole, as its tags may follow its pixels."""
    stated: dict[str, tuple[str, int, int, int]] = {}
    refused: dict[str, str] = {}

    def state(info: ZipInfo, data: bytes, whole: bool) -> bool:
        """Notes what `data`, the start of the member or all of it, says the member is; False when it takes the
        whole member to say."""
        kind = _kind(data)
        try:
            if kind is None:
                raise _NotRead(f"is not a JPEG, a TIFF or a PNG: its first bytes are {data[:8]!r}")
            if kind == TIFF:
                if not whole:
                    return False
                with _tiff(data) as tif:
                    header = _tiff_header(tif)
            elif kind == PNG:
                header = _png_header(data)
            else:
                found = _jpeg_header(data)
                if found is None and not whole:
                    return False
                if found is None:
                    raise _NotRead(f"is a JPEG that ends after {len(data)} bytes, before a frame header (SOF)")
                header = found
            stated[info.filename] = (kind, *header)
        except _NotRead as e:
            refused[info.filename] = str(e)
        return True

    readable = []
    for info in infos:
        if info.flag_bits & 1:
            refused[info.filename] = "is encrypted"
        elif info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
            refused[info.filename] = (f"is compressed by zip method {info.compress_type}; this snippet reads stored "
                                      "and deflated members")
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
    return [Picture(z, i, *stated[i.filename]) for i in infos if i.filename in stated], refused


def _pixels(picture: Picture, ignore_alpha: bool) -> np.ndarray:
    """The picture decoded whole: (height, width, 3) uint8, R, G, B as the file stores them (a JPEG's as its
    decoder converts them from YCbCr). A fourth sample is left out when it is 255 on every pixel or the binding
    says to ignore it, and raises otherwise."""
    data = picture.archive.read(picture.info)
    name, kind, fourth = picture.name, _kind(data), "alpha"
    if kind != picture.kind:
        raise ValueError(f"{name}: a {picture.kind} at open, now a file that starts {data[:8]!r}")
    try:
        if kind == JPEG:
            img = np.asarray(imagecodecs.jpeg_decode(data))
            if img.ndim == 2:                   # grey: the same value in R, G and B
                img = np.broadcast_to(img[:, :, None], (*img.shape, 3))
        elif kind == PNG:       # an RGB PNG that names a transparent colour (tRNS) is decoded with an alpha sample
            img = np.asarray(imagecodecs.png_decode(data))
        else:
            with _tiff(data) as tif:
                _tiff_header(tif)
                page, series = tif.pages[0], tif.series[0]
                img = np.asarray(tif.asarray(series=0))
                kept = [(a, n) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
                img = img.reshape([n for _, n in kept])
                img = img.transpose(["".join(a for a, _ in kept).index(a) for a in "YXS"])  # separate planes: SYX
                extra = [int(e) for e in page.extrasamples]
                fourth = f"fourth sample (ExtraSamples: {EXTRA.get(extra[0], extra[0]) if extra else 'not stated'})"
    except _NotRead as e:
        raise ValueError(f"{name} {e}") from e
    except MemoryError:
        raise
    except Exception as e:      # whatever a decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a {kind} by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    h, w = picture.h, picture.w
    samples = (3, 4) if picture.kind == PNG else (3,) if picture.samples == 1 else (picture.samples,)
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[:2] != (h, w) or img.shape[2] not in samples:
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, but its header gives {h}x{w} (height x "
                         f"width) with {picture.samples} samples of 8 bits a pixel")
    if img.shape[2] == 4 and not ignore_alpha:
        alpha = img[:, :, 3]
        clear = alpha != 255
        if clear.any():
            rows, cols = np.flatnonzero(clear.any(axis=1)), np.flatnonzero(clear.any(axis=0))
            inner = int(clear[1:-1, 1:-1].sum())
            raise ValueError(
                f"{name}: {int(clear.sum())} of the picture's {alpha.size} pixels ({clear.mean():.2%}) are not "
                f"opaque: its {fourth} is {int(alpha[clear].min())}..{int(alpha[clear].max())} there "
                f"({int((alpha == 0).sum())} pixels are 0), in rows {int(rows[0])}..{int(rows[-1])} and columns "
                f"{int(cols[0])}..{int(cols[-1])} of {h}x{w}, "
                + ("all of them on the picture's outermost rows and columns" if not inner else
                   f"{inner} of them inside the picture's outermost rows and columns")
                + f", over stored colour samples {int(img[:, :, :3][clear].min())}..{int(img[:, :, :3][clear].max())}"
                ". The fourth sample is left out only where it is 255 on every pixel of a picture: this snippet "
                "returns R, G and B and has no way to say which pixels a file does not show. params.alpha: ignore "
                "reads the stored R, G, B of every pixel as they are, whatever the fourth sample says")
    return img[:, :, :3]


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension (as
    written: a pattern is matched with the case of its letters) and a first file. Where there are more than LISTED
    folders, their names are written `*` from the deepest level up until the list is that short (`set/*/` for the
    class folders of `set`)."""
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    depth = max((n.count("/") for n in names), default=0)
    found: dict[tuple[str, ...], tuple[Counter, set[str], str]] = {}
    for wild in range(depth, -1, -1):       # the folder levels from `wild` on are written *
        found = {}
        for n in names:
            *folder, file = n.split("/")
            key = tuple(part if level < wild else "*" for level, part in enumerate(folder))
            exts, folders, _ = found.setdefault(key, (Counter(), set(), n))
            exts["." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
            folders.add("/".join(folder))
        if len(found) <= LISTED:
            break
    lines = []
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    for key, (exts, folders, first) in sorted(found.items(), key=lambda kv: (kv[0][:1] == ("__MACOSX",), kv[0])):
        files = ", ".join(f"{n} {ext}" for ext, n in exts.most_common(8))
        lines.append(f"{'/'.join(key) + '/' if key else '(top level)'} ({files}"
                     f"{f' in {len(folders)} folders' * (len(folders) > 1)}; e.g. {first})")
    return "; ".join(lines[:LISTED]) + (f"; ... ({len(lines)} folders)" if len(lines) > LISTED else "")


def _step(n: int) -> int:
    """The smallest of 64, 128, 256, ... that is at least n."""
    return max(64, 1 << (n - 1).bit_length())


def _formats(pictures: list[Picture]) -> str:
    """The formats of the pictures, by their first bytes."""
    kinds = Counter(p.kind for p in pictures)
    four = Counter(p.kind for p in pictures if p.samples == 4)
    grey = sum(p.samples == 1 for p in pictures)
    return ", ".join(f"{n} {kind}" + f" ({four[kind]} of them with a fourth sample)" * bool(four[kind])
                     + f" ({grey} of them grey)" * bool(kind == JPEG and grey) for kind, n in sorted(kinds.items()))


def _fill_share(pictures: list[Picture], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `pictures` its planes on `canvas`."""
    return f"{1 - sum(p.h * p.w for p in pictures) / (len(pictures) * canvas[0] * canvas[1]):.0%}"


def _sizes(pictures: list[Picture]) -> str:
    """What the pictures offer a canvas: their formats, the range of their heights and widths, how many fit each
    square, how many are of each size class, and the smallest canvas that holds them all with its share of fill."""
    tall, wide = max(pictures, key=lambda p: p.h), max(pictures, key=lambda p: p.w)
    fits, s = [], 64
    while True:
        n = sum(p.h <= s and p.w <= s for p in pictures)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(pictures):
            break
        s *= 2
    classes = ", ".join(f"[{h}, {w}] {n}"
                        for (h, w), n in sorted(Counter((_step(p.h), _step(p.w)) for p in pictures).items()))
    return (f"the {len(pictures)} pictures ({_formats(pictures)}, by their first bytes) are "
            f"{min(p.h for p in pictures)} to {tall.h} pixels high and {min(p.w for p in pictures)} to {wide.w} wide "
            f"(height x width; {', '.join(fits)}); the tallest is {tall.member} ({tall.h}x{tall.w}), the widest "
            f"{wide.member} ({wide.h}x{wide.w}). Counted by the smallest [height, width] of 64, 128, 256, ... that "
            f"holds each, the size classes are: {classes}. The smallest canvas that holds them all is canvas: "
            f"[{tall.h}, {wide.w}], of which {_fill_share(pictures, (tall.h, wide.w))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without a picture: where the share of fill is high, "
           "bind one array per size class instead, e.g. as a chain of squares, canvas: [S, S], skip_fitting: "
           "[[S/2, S/2]], skip_larger: true for the pictures that fit SxS and not the next smaller square (the "
           "smallest class has no skip_fitting, the largest takes the largest picture's canvas and no skip_larger), "
           "or by height and by width, canvas: [H, W], skip_fitting: [[H/2, W], [H, W/2]], skip_larger: true")


class _Planes:
    """One file per z plane, each in the centre of a canvas of `fill`, red, green and blue along c. A file is
    decoded when a region that meets it is read; the last one decoded is kept, so the channels and the patches of
    one picture cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the picture costs decoding it whole
    voxel_size_nm = None        # the files of one array need not share a pixel size, and what a TIFF or a JPEG
                                # states is a print resolution

    def __init__(self, pictures: list[Picture], canvas: Size, fill: int, ignore_alpha: bool):
        self._pictures, self._canvas, self._fill, self._ignore_alpha = pictures, canvas, fill, ignore_alpha
        self.shape = (len(pictures), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z], c, y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, c, y, x) for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[c, y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), picture = self._canvas, self._pictures[k]
        top, left = (H - picture.h) // 2, (W - picture.w) // 2
        cs, ys, xs = np.arange(3)[c], np.arange(H)[y], np.arange(W)[x]     # the channels, rows, columns asked for
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + picture.h), (cols >= left) & (cols < left + picture.w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            pixels = self._decoded(k)[np.ix_(rows[on_y] - top, cols[on_x] - left, chans)]      # (y, x, c)
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 3) RGB."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the picture kept is let go before the next is decoded
            self._last = (k, _pixels(self._pictures[k], self._ignore_alpha))
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _natural(name: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a member name: folder by folder, digit runs comparing as numbers (Figura9 before Figura10) and
    before any other text; names that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in name.split("/")], name


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, exclude, canvas = p.get("glob"), p.get("exclude"), p.get("canvas")
    fill, count = p.get("fill", 0), p.get("count")
    skip_larger, skip_fitting, staged = p.get("skip_larger", False), p.get("skip_fitting"), p.get("staged", False)
    alpha = p.get("alpha")
    for key, value in (("glob", glob), ("exclude", exclude)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'set/*/*', got {value!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for key, value in (("skip_larger", skip_larger), ("staged", staged)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if alpha is not None and alpha != "ignore":
        raise ValueError(f"params.alpha is 'ignore' or absent, got {alpha!r}: without it a fourth sample is left "
                         "out where it is 255 on every pixel of a picture and raises otherwise; with 'ignore' it is "
                         "left out whatever it holds")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures, and params.glob the pictures "
                         "inside it")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Picture] = []
    for url in urls:
        z = _Zip(url, io, staged)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the pictures, such as 'set/*/*' "
                             f"(the letters of a pattern match in their own case only); {url} has {_folders(z.zip)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.zip.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)
                 and not (exclude is not None and fnmatchcase(i.filename, exclude))}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}"
                             + (f" and not params.exclude {exclude!r}" if exclude is not None else "")
                             + f"; the zip has {_folders(z.zip)}")
        pictures, refused = _measure(z, [infos[n] for n in sorted(infos, key=_natural)])
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(infos)} files of {url} that params.glob chooses, {len(refused)} are not "
                             f"pictures this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". A file is a JPEG, a TIFF or a PNG by its first bytes, whatever its name. Choose "
                             "a params.glob that does not match them, or leave them out with params.exclude (a "
                             f"pattern over member names); the other {len(pictures)} are {_formats(pictures) or '-'}")
        found += pictures

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f"; of the {len(found)} pictures the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{fitting} and are left out")
        if not rest:
            raise ValueError(f"no picture is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}. "
                         f"Pictures larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no picture is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} pictures (of {len(found)} the glob matches; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    return _Planes(chosen, (H, W), fill, alpha == "ignore")
