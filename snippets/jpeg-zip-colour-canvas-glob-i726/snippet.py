"""Colour 8 bit JPEG images of differing height and width, chosen by glob from the members of a zip, one image per
z plane with red, green and blue as the c axis (`zcyx`, uint8).

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

`open_array` reads each zip's directory and the frame header (SOF) of every image the glob chooses, so the heights
and widths are known before any pixel is decoded: a missing or too small canvas raises there with the sizes of the
whole set, counted by size class, and the canvas that holds it with its share of fill. Images larger than the
canvas can be left out (`skip_larger`) and images that fit a smaller size left to another array (`skip_fitting`,
one size or several), which binds one glob as size classes: every image in exactly one array, on a plane it fills
a good part of. `read` inflates and decodes the files of the planes it is asked for, and none for a region that
lies on the fill. A JPEG with one component (grey) among the others is given as R = G = B.
"""
from collections import Counter
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # markers with no length field: TEM, RSTn, SOI
HEAD = 4096                 # bytes of a member read for its frame header; one that has it later is read whole
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # members closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
LADDER = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)   # a JPEG is at most 65535 a side
LISTED = 20                 # folders an error lists
JPEG_NAMES = (".jpg", ".jpeg", ".jpe", ".jfif")

Size = tuple[int, int]      # (height, width)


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


class Image(NamedTuple):
    """One z plane: a member of a zip and what its frame header states."""
    zip: _Zip
    info: ZipInfo
    h: int
    w: int
    components: int

    @property
    def member(self) -> str:
        return self.info.filename

    @property
    def name(self) -> str:
        return f"{self.zip.url}::{self.info.filename}"


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension and
    a first file, a JPEG where there is one. Where there are more than LISTED folders, their names are written `*`
    from the deepest level up until the list is that short (`set/*/` for the class folders of `set`)."""
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    depth = max((n.count("/") for n in names), default=0)
    for wild in range(depth, -1, -1):       # the folder levels from `wild` on are written *
        found: dict[tuple[str, ...], tuple[Counter, set[str], str, str]] = {}
        for n in names:
            *folder, file = n.split("/")
            key = tuple(part if level < wild else "*" for level, part in enumerate(folder))
            exts, folders, first, jpeg = found.setdefault(key, (Counter(), set(), n, ""))
            ext = "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"
            exts[ext] += 1
            folders.add("/".join(folder))
            if not jpeg and ext in JPEG_NAMES:
                found[key] = (exts, folders, first, n)
        if len(found) <= LISTED:
            break
    lines = []
    # macOS sidecar folders last: their files have the images' names and are not images
    for key, (exts, folders, first, jpeg) in sorted(found.items(), key=lambda kv: (kv[0][:1] == ("__MACOSX",), kv[0])):
        files = ", ".join(f"{n} {ext}" for ext, n in exts.most_common(6))
        lines.append(f"{'/'.join(key) + '/' if key else '(top level)'} ({files}"
                     f"{f' in {len(folders)} folders' * (len(folders) > 1)}; e.g. {jpeg or first})")
    return "; ".join(lines[:LISTED]) + (f"; ... ({len(lines)} folders)" if len(lines) > LISTED else "")


def _frame(head: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, components) from a JPEG's frame header (SOFn), walking the segments before it; None when
    `head`, the start of the file, ends before the header does. Nothing is decoded."""
    if head[:2] != SOI:
        raise ValueError(f"{name} is not a JPEG (starts {head[:4]!r})")
    pos = 2
    while pos + 4 <= len(head):
        if head[pos] != 0xFF:
            raise ValueError(f"{name}: no JPEG marker at byte {pos} (found {head[pos:pos + 2]!r})")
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
                raise ValueError(f"{name}: the JPEG's frame header gives {h}x{w} (height x width); a height that "
                                 "is defined after the scan (DNL) is not read")
            if bits != 8 or n not in (1, 3):
                raise ValueError(f"{name}: a {bits} bit JPEG with {n} components; this snippet reads 8 bit JPEGs "
                                 "with three components (colour) or one (grey, given as R = G = B)")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: _Zip, infos: list[ZipInfo]) -> list[Image]:
    """Each member with the (height, width, components) of its frame header, from the first HEAD bytes of its data
    (the whole member where the frame header lies later, behind an EXIF block or a colour profile). Read by range,
    members that lie close together in the zip are read in one piece: a request for a long run is cheaper than one
    per member, and small members stored one after another cost their part of the zip either way."""
    spans = {id(i): z.span(i, HEAD) for i in infos}
    frames: dict[int, tuple[int, int, int]] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start, end = spans[id(order[k])]
        j = k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, spans[id(order[j])][1]), j + 1
        z.file.hold(start, end)
        for info in order[k:j]:
            name = f"{z.url}::{info.filename}"
            with z.zip.open(info) as member:    # zipfile reads the local header and inflates a deflated member
                frame = _frame(member.read(HEAD), name)
            if frame is None and info.file_size > HEAD:
                frame = _frame(z.zip.read(info), name)
            if frame is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            frames[id(info)] = frame
        k = j
    z.file.drop()
    return [Image(z, i, *frames[id(i)]) for i in infos]


def _fill_share(images: list[Image], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `images` its planes on `canvas`."""
    return f"{1 - sum(i.h * i.w for i in images) / (len(images) * canvas[0] * canvas[1]):.0%}"


def _sizes(images: list[Image]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, how many
    are of each size class, and the smallest canvas that holds them all with its share of fill."""
    tall, wide = max(images, key=lambda i: i.h), max(images, key=lambda i: i.w)
    fits = []
    for s in LADDER:
        n = sum(i.h <= s and i.w <= s for i in images)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(images):
            break
    step = Counter((next(s for s in LADDER if i.h <= s), next(s for s in LADDER if i.w <= s)) for i in images)
    classes = ", ".join(f"[{h}, {w}] {n}" for (h, w), n in sorted(step.items()))
    return (f"the {len(images)} images are {min(i.h for i in images)} to {tall.h} pixels high and "
            f"{min(i.w for i in images)} to {wide.w} wide (height x width; {', '.join(fits)}); the tallest is "
            f"{tall.member} ({tall.h}x{tall.w}), the widest {wide.member} ({wide.h}x{wide.w}). Counted by the "
            f"smallest [height, width] of 64, 128, 256, ... that holds each, the size classes are: {classes}. The "
            f"smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}], of which "
            f"{_fill_share(images, (tall.h, wide.w))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without an image: where the share of fill is high, "
           "bind one array per size class instead, e.g. canvas: [H, W], skip_fitting: [[H/2, W], [H, W/2]], "
           "skip_larger: true for the images counted under [H, W] (higher than H/2 and wider than W/2), with one "
           "skip_fitting size where the class has no smaller one on that side")


class _Planes:
    """One file per z plane, each in the centre of a canvas of `fill`, red, green and blue along c. A file is
    decoded when a region that meets it is read; the last one decoded is kept, so the channels and the patches of
    one image cost one decoding."""
    axes = "zcyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, images: list[Image], canvas: Size, fill: int):
        self._images, self._canvas, self._fill = images, canvas, fill
        self.shape = (len(images), 3, *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z], c, y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, c, y, x) for k in range(len(self._images))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self.shape[1:])[c, y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), image = self._canvas, self._images[k]
        top, left = (H - image.h) // 2, (W - image.w) // 2
        cs, ys, xs = np.arange(3)[c], np.arange(H)[y], np.arange(W)[x]     # the channels, rows, columns asked for
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + image.h), (cols >= left) & (cols < left + image.w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            pixels = self._decoded(k)[np.ix_(rows[on_y] - top, cols[on_x] - left, chans)]      # (y, x, c)
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(pixels, 2, 0)
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 3) RGB: a three-component JPEG's samples, or a grey JPEG's as R = G = B."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the image kept is let go before the next is decoded
            image = self._images[k]
            image.zip.file.hold(*image.zip.span(image.info, image.info.compress_size))
            data = image.zip.zip.read(image.info)       # zipfile inflates the member and checks its CRC
            image.zip.file.drop()
            if data[:2] != SOI:
                raise ValueError(f"{image.name} is not a JPEG (starts {data[:4]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            stated = (image.h, image.w) if image.components == 1 else (image.h, image.w, 3)
            if a.dtype != self.dtype or a.shape != stated:
                raise ValueError(f"{image.name}: decoded as {a.dtype} {a.shape}, but its frame header gives "
                                 f"{image.h}x{image.w} (height x width) with {image.components} components of 8 "
                                 "bits")
            if a.ndim == 2:                     # grey: the same value in R, G and B
                a = np.broadcast_to(a[:, :, None], (*a.shape, 3))
            self._last = (k, a)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, fill, count = p.get("glob"), p.get("canvas"), p.get("fill", 0), p.get("count")
    skip_larger, skip_fitting, staged = p.get("skip_larger", False), p.get("skip_fitting"), p.get("staged", False)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/*/*.jpg', got {glob!r}")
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
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Image] = []
    for url in urls:
        z = _Zip(url, io, staged)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'set/*/*.jpg'; {url} has {_folders(z.zip)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.zip.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z.zip)}")
        found += _frames(z, [infos[n] for n in sorted(infos)])

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f"; of the {len(found)} images the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{fitting} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {fitting}; {_sizes(found)}")
    if canvas is None:
        raise ValueError(f"params.canvas is required: [height, width] of every plane; {_sizes(rest)}{left}. "
                         f"Images larger than the canvas raise, or are left out with skip_larger: true. {CLASSES}")
    H, W = canvas
    larger = [i for i in rest if i.h > H or i.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].h}x{larger[0].w}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         f"array. {CLASSES}")
    chosen = [i for i in rest if i.h <= H and i.w <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches; on canvas {H}x{W} "
                         f"{_fill_share(chosen, (H, W))} of the array is fill)")
    return _Planes(chosen, (H, W), fill)
