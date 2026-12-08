"""Grey 8 bit JPEG images of differing height and width, chosen by glob from the members of a zip, one image per z
plane.

An array has one shape, so every plane is `params.canvas` (height, width). An image's pixels sit unchanged in the
centre of its plane, at row (height - h) // 2 and column (width - w) // 2, and the rest of the plane is
`params.fill` (0 unless given). Nothing is cropped or resampled.

`open_array` reads each zip's directory and the frame header (SOF) of every image the glob chooses, so the heights
and widths are known before any pixel is decoded: a missing or too small canvas raises there with the sizes of the
whole array and the smallest canvas that holds it, images larger than the canvas can be left out (`skip_larger`)
and images that fit a smaller size left to another array (`skip_fitting`). A JPEG with three components is read
only with `samples: grey`, as the one plane its three samples are identical copies of. `read` inflates and decodes
the files of the planes it is asked for, and none for a region that lies on the fill.
"""
from fnmatch import fnmatchcase
from typing import BinaryIO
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
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
LISTED = 30                 # folders an error lists

Found = tuple[ZipFile, str, str, int, int, int]     # (zip, its url, member, height, width, components)


class _Held:
    """A zip's file with one run of its bytes held in memory, for zipfile to read through. `io` serves every read
    from 1 MiB blocks, so the thousands of small reads that the headers of a zip's members take are answered from
    one read of the run they lie in; a read outside the run goes to the file."""

    def __init__(self, f: BinaryIO):
        self._f, self._start, self._run = f, 0, b""

    def hold(self, start: int, end: int) -> None:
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


def _open_zip(url: str, io: IO) -> tuple[ZipFile, _Held]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:                        # a server that ignores Range says so at the first read, of the zip's directory
        f = _Held(io.open(url))
        return ZipFile(f), f    # zipfile needs seek, tell and read of its file, no more
    except NeedsFetch:
        f = _Held(open(io.fetch(url), "rb"))
        return ZipFile(f), f


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files in each and the first
    of them. Where there are more than LISTED, the deepest folders are counted into their parents until the list is
    that short."""
    count: dict[tuple[str, ...], tuple[int, str]] = {}      # folder -> (files, the first of them by name)
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder = tuple(n.split("/")[:-1])
            count[folder] = (count[folder][0] + 1, count[folder][1]) if folder in count else (1, n)
    merged: set[tuple[str, ...]] = set()
    while len(count) > LISTED and max(map(len, count)) > 1:
        depth = max(map(len, count))
        for folder in sorted(f for f in count if len(f) == depth):
            n, first = count.pop(folder)
            up = count.get(folder[:-1], (0, first))
            count[folder[:-1]] = (up[0] + n, min(up[1], first))
            merged.add(folder[:-1])
    shown = [f"{'/'.join(f) + '/' if f else '(top level)'} ({n} files{', subfolders included' * (f in merged)}, "
             f"e.g. {first})" for f, (n, first) in sorted(count.items())]
    return ", ".join(shown[:LISTED]) + (f", ... ({len(shown)} folders)" if len(shown) > LISTED else "")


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
                                 "with one component (grey) or three")
            return h, w, n
        elif marker in (0xDA, 0xD9):    # start of scan, end of image
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            pos += 2 + int.from_bytes(head[pos + 2:pos + 4], "big")
    return None


def _frames(z: ZipFile, f: _Held, infos: list[ZipInfo], url: str) -> list[tuple[int, int, int]]:
    """(height, width, components) of each member, from the first HEAD bytes of its data (the whole member where
    the frame header lies later, behind an EXIF block or a colour profile). Members that lie close together in the
    zip are read in one piece: a request for a long run is cheaper than one per member, and small members stored
    one after another cost their part of the zip either way."""
    span = {id(i): 30 + len(i.filename.encode()) + SLACK + HEAD for i in infos}
    frames: dict[int, tuple[int, int, int]] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.hold(start, end)
        for info in order[k:j]:
            name = f"{url}::{info.filename}"
            with z.open(info) as member:        # zipfile reads the local header and inflates a deflated member
                frame = _frame(member.read(HEAD), name)
            if frame is None and info.file_size > HEAD:
                frame = _frame(z.read(info), name)
            if frame is None:
                raise ValueError(f"{name}: the JPEG ends after {info.file_size} bytes, before a frame header (SOF)")
            frames[id(info)] = frame
        k = j
    f.drop()
    return [frames[id(i)] for i in infos]


def _sizes(found: list[Found]) -> str:
    """What the images offer a canvas: the range of their heights and widths, how many fit each square, and the
    smallest canvas that holds them all."""
    hs, ws = [f[3] for f in found], [f[4] for f in found]
    kh, kw = int(np.argmax(hs)), int(np.argmax(ws))
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for h, w in zip(hs, ws))
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(found):
            break
    return (f"the {len(found)} images are {min(hs)} to {hs[kh]} pixels high and {min(ws)} to {ws[kw]} wide (height "
            f"x width; {', '.join(fits)}); the tallest is {found[kh][2]} ({hs[kh]}x{ws[kh]}), the widest "
            f"{found[kw][2]} ({hs[kw]}x{ws[kw]}); the smallest canvas that holds them all is canvas: "
            f"[{hs[kh]}, {ws[kw]}]")


class _Canvas:
    """One file per z plane, each in the centre of a canvas of `fill`. A file is decoded when a region that meets
    it is read; the last one decoded is kept, so the patches of one image cost one decoding."""
    axes = "zyx"
    dtype = np.dtype("uint8")
    access = "plane"            # one file per z plane: a y/x region that meets the image costs decoding it whole
    voxel_size_nm = None        # a JPEG's JFIF density is a print size, not a pixel size

    def __init__(self, planes: list[Found], canvas: tuple[int, int], fill: int):
        self._planes, self._canvas, self._fill = planes, canvas, fill
        self.shape = (len(planes), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z], y, x)   # IndexError when out of range, like numpy
        planes = [self._plane(k, y, x) for k in range(len(self._planes))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.broadcast_to(np.uint8(0), self._canvas)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (y, x) of plane k: file k's pixels where the region meets them, fill elsewhere."""
        (H, W), (h, w) = self._canvas, self._planes[k][3:5]
        top, left = (H - h) // 2, (W - w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]                   # the canvas rows and columns asked for
        rows, cols = np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + h), (cols >= left) & (cols < left + w)
        out = np.full((len(rows), len(cols)), self._fill, self.dtype)
        if on_y.any() and on_x.any():
            out[np.ix_(on_y, on_x)] = self._image(k)[np.ix_(rows[on_y] - top, cols[on_x] - left)]
        return out[0 if np.ndim(ys) == 0 else slice(None), 0 if np.ndim(xs) == 0 else slice(None)]

    def _image(self, k: int) -> np.ndarray:
        """File k decoded, (h, w): a grey JPEG's samples, or the one plane a three-component JPEG's samples are
        identical copies of."""
        if self._last is None or self._last[0] != k:
            z, url, member, h, w, n = self._planes[k]
            name = f"{url}::{member}"
            data = z.read(member)               # zipfile inflates the member and checks its CRC
            if data[:2] != SOI:
                raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.dtype != self.dtype or a.shape != ((h, w) if n == 1 else (h, w, 3)):
                raise ValueError(f"{name}: decoded as {a.dtype} {a.shape}, but its frame header gives {h}x{w} "
                                 f"(height x width) with {n} components of 8 bits")
            if n == 3:
                differ = (a != a[..., :1]).any(axis=2)
                if differ.any():
                    raise ValueError(f"{name}: a colour JPEG, its R, G and B samples differ in {int(differ.sum())} "
                                     f"of {h * w} pixels; params.samples 'grey' reads only three-component JPEGs "
                                     "whose samples are identical copies, and this snippet reads no colour")
                a = a[..., 0]
            self._last = (k, a)
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, samples, fill, count = p.get("glob"), p.get("canvas"), p.get("samples"), p.get("fill", 0), \
        p.get("count")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'crops/diatoms/*.jpg', got {glob!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if samples not in (None, "grey"):
        raise ValueError(f"params.samples must be 'grey' (or absent), got {samples!r}")
    if not isinstance(fill, int) or isinstance(fill, bool) or not 0 <= fill <= 255:
        raise ValueError(f"params.fill must be a whole number from 0 to 255, got {fill!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Found] = []
    for url in urls:
        z, f = _open_zip(url, io)
        if glob is None:
            raise ValueError("params.glob is required: the member name pattern of the images, such as "
                             f"'crops/diatoms/*.jpg'; {url} has {_folders(z)}")
        # a name the directory lists twice is read as zipfile reads it, from its last entry
        infos = {i.filename: i for i in z.infolist() if not i.is_dir() and fnmatchcase(i.filename, glob)}
        if not infos:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip has {_folders(z)}")
        names = sorted(infos)
        frames = _frames(z, f, [infos[n] for n in names], url)
        found += [(z, url, n, *frame) for n, frame in zip(names, frames)]

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in found if f[3] > skip_fitting[0] or f[4] > skip_fitting[1]]
        left = (f"; of the {len(found)} images the glob matches, {len(found) - len(rest)} fit params.skip_fitting "
                f"{skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    if canvas is None:
        raise ValueError("params.canvas is required: [height, width] of every plane; "
                         f"{_sizes(rest)}{left}. Images larger than the canvas raise, or are left out with "
                         "skip_larger: true")
    H, W = canvas
    larger = [f for f in rest if f[3] > H or f[4] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. {larger[0][1]}::"
                         f"{larger[0][2]} ({larger[0][3]}x{larger[0][4]}); {_sizes(rest)}{left}. Nothing is "
                         "cropped: give a canvas that holds them, or skip_larger: true to leave them out of the "
                         "array")
    chosen = [f for f in rest if f[3] <= H and f[4] <= W]
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(chosen):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(chosen)} images (of {len(found)} the glob matches)")
    colour = [f for f in chosen if f[5] == 3]
    if colour and samples is None:
        raise ValueError(f"{len(colour)} of the array's {len(chosen)} images are JPEGs with three components, e.g. "
                         f"{colour[0][1]}::{colour[0][2]} (the others have one, grey). Give samples: grey to read "
                         "a three-component JPEG as the one plane its samples are identical copies of (a grey "
                         "image saved as colour; a file whose samples differ raises when it is read), or a glob "
                         "without them. This snippet reads no colour")
    if samples is not None and not colour:
        raise ValueError(f"params.samples is 'grey', but all {len(chosen)} images of the array are JPEGs with one "
                         "component; drop it")
    return _Canvas(chosen, (H, W), fill)
