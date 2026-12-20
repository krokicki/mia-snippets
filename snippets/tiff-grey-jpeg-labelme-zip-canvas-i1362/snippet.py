"""8 bit pictures of differing height and width in a zip, grey TIFFs and grey or colour JPEGs mixed, and the
LabelMe JSON that lies beside each one under the same name: either the pictures (`read: image`, `zcyx` uint8 with
R, G, B along c, or `read: grey`, `zyx` uint8, for pictures that are all grey) or the JSONs' shapes filled on the
same planes (`read: instance` or `semantic`, `zyx` uint16), one picture per z plane on a canvas the binding gives.

A plane is a member that `params.glob` chooses and that is not a `.json`; its annotation is the member of the same
folder and name with the extension `.json` (`a/1-202.tif` with `a/1-202.json`). The JSON's `imagePath` holds a name
the picture had elsewhere and is not used, and the copy of the picture a JSON embeds (`imageData`) is not read. The
planes, their order (by member name, digit runs as numbers) and their place on the canvas are the same for every
`read`, so plane k of a label is the JSON of plane k's picture: bind the raw and its labels with the same urls,
glob, exclude, canvas and skip params.

An array has one shape, so every plane is `params.canvas` (height, width). A picture's pixels, or the shapes of its
JSON, sit unchanged in the centre of the plane, the picture's first row at (height - h) // 2 and its first column
at (width - w) // 2; the rest of the plane is 0. Nothing is cropped or resampled. Pictures larger than the canvas
can be left out (`skip_larger`) and pictures that fit a smaller size left to another array (`skip_fitting`), which
binds one glob as size classes.

A file is a TIFF or a JPEG by its first bytes, never by its name. A TIFF is one page of 8 bits a sample, grey
(photometric MINISBLACK) or RGB; a JPEG has one component (grey) or three. `read: image` gives a grey picture as
R = G = B; `read: grey` gives the one sample of each picture and refuses an array that holds a colour picture.

A shape is a `polygon` (its points), a `rectangle` (the box between two corners, or its four corners) or a `circle`
(its centre and a point on it), filled over the pixels whose centres lie inside it, largest first, so a shape drawn
inside another stays visible. A JSON's outlines are in the pixels of the grid it declares, `imageHeight` x
`imageWidth`, which must be its picture's size. A shape that encloses no area (a polygon of one or two points, a
`point`, a `line`, a `linestrip`) fails the open, which lists them, until the binding says `skip_no_area: true`.

`open_array` reads the zip's directory and the header of every picture the glob chooses (the first 4 KiB of a
member; a TIFF whose tags follow its pixels whole), and for a label the JSON of each of them, so sizes, shape types
and labels are known and checked before any plane is asked for. `read` decodes the pictures of the planes it is
asked for, or fills the shapes that meet the region.
"""
import json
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

READS = ("image", "grey", "instance", "semantic")
JPEG, TIFF = "JPEG", "TIFF"
# what a file's first bytes say it is; TIFF is classic or BigTIFF, of either byte order
MAGIC = ((b"\xff\xd8", JPEG), (b"II*\x00", TIFF), (b"MM\x00*", TIFF), (b"II+\x00", TIFF), (b"MM\x00+", TIFF))
# the JPEG frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # JPEG markers with no length field: TEM, RSTn, SOI
# the tags of a TIFF's first IFD that say what its one picture is, each a single SHORT or LONG held in its entry
WIDTH, LENGTH, BITS, PHOTOMETRIC, DESCRIPTION, SAMPLES, FORMAT = 256, 257, 258, 262, 270, 277, 339
KINDS = ("polygon", "rectangle", "circle")      # the shape_type values that enclose an area this snippet fills
NO_AREA = ("point", "line", "linestrip")        # those that enclose none, as a polygon of one or two points does
# (zip url, member, CRC, length) -> a JSON read before, without the picture it embeds: the arrays of one job that
# bind one zip as several size classes each need every JSON of it, and inflate and parse them once
_NOTES: dict[tuple[str, str, int, int], dict] = {}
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
    when it can be and staged whole when it cannot (a server without Range, a deflated member of an outer zip)."""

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
        are read in one piece: a request for a long run is cheaper than one per member."""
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
    """One z plane: a picture member of a zip, what its header states, and the JSON that annotates it."""
    archive: _Zip
    info: ZipInfo
    note: ZipInfo           # the member of the same folder and name with the extension .json
    kind: str               # JPEG or TIFF, by the file's first bytes
    h: int
    w: int
    samples: int            # a pixel's samples as the header states them: 1 (grey) or 3 (colour)

    @property
    def member(self) -> str:
        return self.info.filename

    @property
    def name(self) -> str:
        return f"{self.archive.url}::{self.info.filename}"


class Shape(NamedTuple):
    """One shape of a JSON, in the pixels of its picture."""
    number: int             # its 1-based place in the file's shapes list, the id `read: instance` gives it
    label: str
    round: bool             # a circle: `points` is [[cx, cy], [r, r]]
    points: np.ndarray      # else the closed outline, (N, 2) float64 of x, y
    area: float
    box: tuple[float, float, float, float]      # x0, y0, x1, y1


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


def _tiff(data: bytes) -> tifffile.TiffFile:
    """A member's bytes as a TIFF."""
    try:
        return tifffile.TiffFile(BytesIO(data))
    except (tifffile.TiffFileError, struct.error) as e:     # struct.error: cut short inside its header
        raise _NotRead(f"starts like a TIFF but cannot be read as one: {e}") from e


def _tiff_head(head: bytes) -> tuple[int, int, int] | None:
    """(height, width, 1) of a grey TIFF from the start of the file, where that says all of it: a classic TIFF
    whose first and only IFD lies in `head` and states one unsigned sample of 8 bits a pixel, photometric
    MINISBLACK. None for any other file, which is then read whole and judged by `_tiff_header`: an IFD that
    follows the pixels, an RGB picture, a BigTIFF, several pages, an ImageJ stack, a TIFF this snippet does not
    read."""
    order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(head[:4])
    if order is None or len(head) < 10:
        return None
    (ifd,) = struct.unpack_from(order + "I", head, 4)
    if ifd + 2 > len(head):
        return None
    (n,) = struct.unpack_from(order + "H", head, ifd)
    end = ifd + 2 + 12 * n
    if end + 4 > len(head) or struct.unpack_from(order + "I", head, end)[0]:       # cut short, or a second page
        return None
    tags = {SAMPLES: 1, FORMAT: 1}          # the values a TIFF without these tags has
    for at in range(ifd + 2, end, 12):
        tag, kind, count = struct.unpack_from(order + "HHI", head, at)
        if tag == DESCRIPTION:              # ImageJ writes a stack's planes behind one IFD and says so here
            (where,) = struct.unpack_from(order + "I", head, at + 8)
            text = head[at + 8:at + 8 + count] if count <= 4 else head[where:where + count]
            if len(text) < count or b"images=" in text:
                return None
        elif tag in (WIDTH, LENGTH, BITS, PHOTOMETRIC, SAMPLES, FORMAT):
            if count != 1 or kind not in (3, 4):
                return None
            (tags[tag],) = struct.unpack_from(order + "HI"[kind - 3], head, at + 8)
    if (tags.get(BITS), tags.get(PHOTOMETRIC), tags[SAMPLES], tags[FORMAT]) != (8, 1, 1, 1):
        return None
    if not tags.get(WIDTH) or not tags.get(LENGTH):
        return None
    return tags[LENGTH], tags[WIDTH], 1


def _tiff_header(tif: tifffile.TiffFile) -> tuple[int, int, int]:
    """(height, width, samples) of a TIFF that holds one picture of 8 bits a sample on one page, grey (photometric
    MINISBLACK, 1 sample a pixel) or RGB (3 samples); any other TIFF raises and says what the file holds."""
    if not len(tif.pages) or not len(tif.series):       # a file cut short after its header
        raise _NotRead("starts like a TIFF but holds no image")
    page, series = tif.pages[0], tif.series[0]
    axes = "".join(a for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX")
    dtype, samples = np.dtype(series.dtype), int(page.samplesperpixel)
    what = (f"is a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with axes {series.axes!r} "
            f"{tuple(series.shape)}, {dtype.name} samples, {samples} a pixel, photometric "
            f"{getattr(page.photometric, 'name', page.photometric)}")
    grey = sorted(axes) == sorted("YX") and samples == 1 and int(page.photometric) == 1
    rgb = sorted(axes) == sorted("YXS") and samples == 3 and int(page.photometric) == 2
    if len(tif.pages) != 1 or len(tif.series) != 1 or dtype != np.uint8 or not (grey or rgb):
        raise _NotRead(f"{what}; of TIFFs this snippet reads one picture per file, a single page of 8 bits a "
                       "sample that is grey (photometric MINISBLACK, 1 sample a pixel, axes YX) or RGB (3 samples "
                       "a pixel, axes YXS, or SYX with the samples in separate planes)")
    sizes = dict(zip(series.axes, series.shape))
    return int(sizes["Y"]), int(sizes["X"]), samples


def _measure(z: _Zip, pairs: list[tuple[ZipInfo, ZipInfo]]) -> tuple[list[Picture], dict[str, str]]:
    """Each (picture member, its JSON) as a Picture, with the format its first bytes say and the (height, width,
    samples) of its header; and, by member name, what each member is that is no picture this snippet reads. A
    header is read from the first HEAD bytes of the member where they hold it: a JPEG's frame header, a grey
    TIFF's first IFD. A JPEG whose frame header lies later (behind an EXIF block or a colour profile) and a TIFF
    whose start does not say all of it (its IFD follows the pixels, or it is not one grey page) are read whole."""
    stated: dict[str, tuple[str, int, int, int]] = {}
    refused: dict[str, str] = {}

    def state(info: ZipInfo, data: bytes, whole: bool) -> bool:
        """Notes what `data`, the start of the member or all of it, says the member is; False when it takes the
        whole member to say."""
        kind = _kind(data)
        try:
            if kind is None:
                raise _NotRead(f"is not a TIFF or a JPEG: its first bytes are {data[:8]!r}")
            if kind == TIFF:
                found = _tiff_head(data)
                if found is None and not whole:
                    return False
                if found is None:
                    with _tiff(data) as tif:
                        found = _tiff_header(tif)
                header = found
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
    for info, _ in pairs:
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
    return [Picture(z, i, note, *stated[i.filename]) for i, note in pairs if i.filename in stated], refused


def _pixels(picture: Picture) -> np.ndarray:
    """The picture decoded whole: (height, width, samples) uint8 with the 1 or 3 samples its header states, as the
    file stores them (a colour JPEG's R, G, B as its decoder converts them from YCbCr)."""
    data = picture.archive.read(picture.info)
    name, kind = picture.name, _kind(data)
    if kind != picture.kind:
        raise ValueError(f"{name}: a {picture.kind} at open, now a file that starts {data[:8]!r}")
    try:
        if kind == JPEG:
            img = np.asarray(imagecodecs.jpeg_decode(data))
        else:
            with _tiff(data) as tif:
                samples = _tiff_header(tif)[2]      # the whole file is judged here, where open read its start
                series = tif.series[0]
                img = np.asarray(tif.asarray(series=0))
                kept = [(a, n) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
                img = img.reshape([n for _, n in kept])
                img = img.transpose(["".join(a for a, _ in kept).index(a) for a in "YXS"[:2 + (samples == 3)]])
    except _NotRead as e:
        raise ValueError(f"{name} {e}") from e
    except MemoryError:
        raise
    except Exception as e:      # whatever a decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a {kind} by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if img.ndim == 2:
        img = img[:, :, None]
    if img.dtype != np.uint8 or img.shape != (picture.h, picture.w, picture.samples):
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, but its header gives {picture.h}x{picture.w} "
                         f"(height x width) with {picture.samples} samples of 8 bits a pixel")
    return img


def _quoted(label: str) -> str:
    """A label as a JSON string, which is a YAML string as well: letters outside ASCII are written as escapes
    ("ABO\\u2083"), so a label can be copied into a binding whatever it holds."""
    return json.dumps(label)


def _points(s: dict) -> np.ndarray | None:
    """A shape's points as (N, 2) float64 of x, y; None when they are not a list of finite pairs."""
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError):
        return None
    return pts if pts.ndim == 2 and pts.shape[1] == 2 and np.isfinite(pts).all() else None


def _shape(s: dict, n: int, where: str) -> Shape:
    """Shape `n` of a JSON as a Shape, in the pixels of its picture."""
    label, kind = s["label"], s.get("shape_type") or "polygon"      # files older than shape_type hold polygons
    where = f"{where}: shape {n} ({_quoted(label)})"
    pts = _points(s)
    if pts is None:
        raise ValueError(f"{where}: its points are not a list of finite [x, y] pairs")
    if kind == "circle":        # the centre and a point on the circle, as labelme draws it
        if len(pts) != 2 or not np.hypot(*(pts[1] - pts[0])) > 0:
            raise ValueError(f"{where} is not a circle of a centre and another point on it: {pts.tolist()}")
        centre, radii = pts[0], np.full(2, np.hypot(*(pts[1] - pts[0])))
        return Shape(n, label, True, np.stack([centre, radii]), float(np.pi * radii[0] * radii[1]),
                     (*(centre - radii), *(centre + radii)))
    if kind == "rectangle" and len(pts) == 2:       # two opposite corners, in any order
        (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)
        pts = np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]])
    if len(pts) < 3 or (kind == "rectangle" and len(pts) != 4):
        raise ValueError(f"{where} is a {kind} of {len(pts)} points, not an outline: a polygon has 3 or more, a "
                         "rectangle 2 opposite corners or its 4 corners")
    x, y = pts[:, 0], pts[:, 1]
    area = abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2
    return Shape(n, label, False, pts, area, (float(x.min()), float(y.min()), float(x.max()), float(y.max())))


def _in_polygon(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed outline, by the even-odd rule."""
    xa, ya = pts[:, 0], pts[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(pts)), count)                           # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r + 0.5 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64) - x0    # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _in_ellipse(points: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels whose centres lie in or on the circle about points[0], whose radius
    is in points[1] along x and along y."""
    (cx, cy), (rx, ry) = points
    dy, dx = (np.arange(y0, y1) + 0.5 - cy) / ry, (np.arange(x0, x1) + 0.5 - cx) / rx
    return dy[:, None] ** 2 + dx[None, :] ** 2 <= 1


def _paint(shapes: list[Shape], values: list[int], y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of a picture's grid with each shape filled by its value, largest first, so
    the smaller of two shapes that overlap is on top (file order breaks ties). 0 is background."""
    out = np.zeros((y1 - y0, x1 - x0), np.uint16)
    for i in sorted(range(len(shapes)), key=lambda i: -shapes[i].area):
        s = shapes[i]
        bx0, bx1 = int(np.clip(np.floor(s.box[0]), x0, x1)), int(np.clip(np.ceil(s.box[2]), x0, x1))
        by0, by1 = int(np.clip(np.floor(s.box[1]), y0, y1)), int(np.clip(np.ceil(s.box[3]), y0, y1))
        if by0 >= by1 or bx0 >= bx1:
            continue                # the shape does not reach the asked region
        inside = (_in_ellipse if s.round else _in_polygon)(s.points, by0, by1, bx0, bx1)
        out[by0 - y0:by1 - y0, bx0 - x0:bx1 - x0][inside] = values[i]
    return out


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob, for an error message: its folders with the number of files of each extension (as
    written: a pattern is matched with the case of its letters) and a first file. Where there are more than LISTED
    folders, their names are written `*` from the deepest level up until the list is that short."""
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
    """The formats of the pictures, by their first bytes, and how many of each are grey."""
    out = []
    for kind, n in sorted(Counter(p.kind for p in pictures).items()):
        grey = sum(p.kind == kind and p.samples == 1 for p in pictures)
        out.append(f"{n} {kind} ({grey} grey, {n - grey} colour)")
    return ", ".join(out)


def _fill_share(pictures: list[Picture], canvas: Size) -> str:
    """The share of an array's pixels that would lie outside its pictures, were `pictures` its planes."""
    return f"{1 - sum(p.h * p.w for p in pictures) / (len(pictures) * canvas[0] * canvas[1]):.0%}"


def _sizes(pictures: list[Picture]) -> str:
    """What the pictures offer a canvas: their formats, the range of their heights and widths, how many fit each
    square, how many are of each size and size class, and the smallest canvas that holds them all."""
    tall, wide = max(pictures, key=lambda p: p.h), max(pictures, key=lambda p: p.w)
    fits, s = [], 64
    while True:
        n = sum(p.h <= s and p.w <= s for p in pictures)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(pictures):
            break
        s *= 2
    exact = Counter((p.h, p.w) for p in pictures).most_common()
    common = ", ".join(f"[{h}, {w}] {n}" for (h, w), n in exact[:8] if n > 1)
    classes = ", ".join(f"[{h}, {w}] {n}"
                        for (h, w), n in sorted(Counter((_step(p.h), _step(p.w)) for p in pictures).items()))
    return (f"the {len(pictures)} pictures ({_formats(pictures)}, by their first bytes) are "
            f"{min(p.h for p in pictures)} to {tall.h} pixels high and {min(p.w for p in pictures)} to {wide.w} wide "
            f"(height x width; {', '.join(fits)}); the tallest is {tall.member} ({tall.h}x{tall.w}), the widest "
            f"{wide.member} ({wide.h}x{wide.w}). They have {len(exact)} different sizes"
            + (f", shared by more than one picture: {common}" if common else "")
            + ". Counted by the smallest [height, width] of 64, 128, 256, ... that holds each, the size classes "
            f"are: {classes}. The smallest canvas that holds them all is canvas: [{tall.h}, {wide.w}], of which "
            f"{_fill_share(pictures, (tall.h, wide.w))} would lie outside the pictures")


CLASSES = ("An array whose planes are mostly empty gives crops without a picture: where that share is high, bind "
           "one raw (and its labels, with the same params) per size class instead, e.g. as a chain of squares, "
           "canvas: [S, S], skip_fitting: [[S/2, S/2]], skip_larger: true for the pictures that fit SxS and not "
           "the next smaller square (the smallest class has no skip_fitting, the largest takes the largest "
           "picture's canvas and no skip_larger), or by height and by width, canvas: [H, W], skip_fitting: "
           "[[H/2, W], [H, W/2]], skip_larger: true")


class _Planes:
    """One picture per z plane, in the centre of a canvas of zeros: its pixels (R, G, B along c when `colour`,
    else its one grey sample), or the shapes of its JSON. What lies under a region is made when the region is
    read; the last picture decoded is kept, so the channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the picture costs the whole file
    voxel_size_nm = None        # a LabelMe JSON has no pixel size, and what a TIFF or a JPEG states is a print size

    def __init__(self, pictures: list[Picture], canvas: Size, colour: bool,
                 shapes: list[list[Shape]] | None, values: list[list[int]] | None):
        self._pictures, self._canvas, self._colour = pictures, canvas, colour
        self._shapes, self._values = shapes, values
        self.axes = "zcyx" if colour else "zyx"
        self.shape = (len(pictures), *((3,) if colour else ()), *canvas)
        self.dtype = np.dtype("uint8" if shapes is None else "uint16")
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in "zcyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z], c, y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, c, y, x) for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *self._plane(0, c, slice(0, 0), slice(0, 0)).shape[:-2],
                             *np.empty(self._canvas, bool)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: what picture k has where the region meets it, 0 elsewhere."""
        (H, W), picture = self._canvas, self._pictures[k]
        top, left = (H - picture.h) // 2, (W - picture.w) // 2
        ys, xs = np.arange(H)[y], np.arange(W)[x]           # the rows and columns asked for
        cs = np.arange(3)[c] if self._colour else np.int64(0)
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + picture.h), (cols >= left) & (cols < left + picture.w)
        out = np.zeros((len(chans), len(rows), len(cols)), self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            r, q = rows[on_y] - top, cols[on_x] - left      # the picture's own rows and columns under the region
            where = np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))
            if self._shapes is None:        # a grey picture has one sample, given as each of R, G and B
                out[where] = np.moveaxis(self._decoded(k)[np.ix_(r, q, chans if picture.samples == 3 else 0 * chans)],
                                         2, 0)
            else:
                r0, q0 = int(r.min()), int(q.min())
                box = _paint(self._shapes[k], self._values[k], r0, int(r.max()) + 1, q0, int(q.max()) + 1)
                out[where] = box[np.ix_(r - r0, q - q0)][None]
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 1) grey or (h, w, 3) RGB."""
        if self._last is None or self._last[0] != k:
            self._last = None                   # the picture kept is let go before the next is decoded
            self._last = (k, _pixels(self._pictures[k]))
        return self._last[1]


def _size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def _natural(name: str) -> tuple[list[list[tuple[int, int, str]]], str]:
    """Sort key of a member name: folder by folder, digit runs comparing as numbers (9 before 10) and before any
    other text; names that differ only in how a number is written keep the order of their strings."""
    return [[(0, int(t), "") if "0" <= t[0] <= "9" else (1, 0, t) for t in re.split(r"([0-9]+)", part) if t]
            for part in name.split("/")], name


def _stem(member: str) -> str:
    """A member's name without its extension, folders kept: 'a/b.c.png' -> 'a/b.c'."""
    folder, sep, file = member.rpartition("/")
    return folder + sep + (file.rpartition(".")[0] if "." in file.strip(".") else file)


def _pairs(z: _Zip, glob: str, exclude: str | None) -> list[tuple[ZipInfo, ZipInfo]]:
    """The picture members the glob chooses, in plane order, each with the JSON of its folder and name."""
    # a name the directory lists twice is read as zipfile reads it, from its last entry
    members = {i.filename: i for i in z.zip.infolist() if not i.is_dir()}
    chosen = [n for n in members if fnmatchcase(n, glob) and not n.lower().endswith(".json")
              and not (exclude is not None and fnmatchcase(n, exclude))]
    if not chosen:
        raise ValueError(f"no member of {z.url} that is not a .json matches params.glob {glob!r}"
                         + (f" and not params.exclude {exclude!r}" if exclude is not None else "")
                         + f"; the zip has {_folders(z.zip)}")
    chosen.sort(key=_natural)
    stems = Counter(_stem(n) for n in chosen)
    twice = sorted(n for n in chosen if stems[_stem(n)] > 1)
    if twice:
        raise ValueError(f"{z.url}: {len(twice)} of the files params.glob chooses share a folder and a name and "
                         f"differ in their extension only, so one .json would annotate several pictures: "
                         f"{twice[:LISTED]}; leave all but one of each out with params.exclude")
    alone = [n for n in chosen if _stem(n) + ".json" not in members]
    if alone:
        raise ValueError(f"{z.url}: {len(alone)} of the {len(chosen)} files params.glob chooses have no .json of "
                         f"their folder and name beside them: {alone[:LISTED]}"
                         + (f" ... ({len(alone)} in all)" if len(alone) > LISTED else "")
                         + ". Every plane is a picture with its LabelMe JSON (a/01.png with a/01.json), for the "
                         "pictures and for the labels alike; choose a params.glob that does not match the others "
                         f"or leave them out with params.exclude. The zip has {_folders(z.zip)}")
    return [(members[n], members[_stem(n) + ".json"]) for n in chosen]


def _document(data: bytes, where: str) -> dict:
    """A LabelMe JSON's document without the picture it embeds. `imageData` is the picture again as base64, most
    of the file's bytes; its text is taken out before the file is parsed, where it is plain base64."""
    found = re.search(rb'"imageData"\s*:\s*"', data)
    if found:
        end = data.find(b'"', found.end())
        if end > 0 and data.find(b"\\", found.end(), end) < 0:      # no escape: the string ends at that quote
            data = data[:found.end()] + data[end:]
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{where}: not a JSON file ({e}): it starts {data[:8]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{where}: a JSON file without a shapes list, not a LabelMe annotation")
    for key in ("imageHeight", "imageWidth"):
        if isinstance(doc.get(key), bool) or not isinstance(doc.get(key), int) or doc[key] <= 0:
            raise ValueError(f"{where}: {key} is {doc.get(key)!r}, not an image size in pixels")
    doc.pop("imageData", None)
    return doc


def _annotations(pictures: list[Picture], skip_no_area: bool, single: bool) -> list[list[Shape]]:
    """The shapes of each picture's JSON, in the picture's pixels. Every file is read and checked, and what does
    not fit is raised in one error for the whole set: a grid that is not the picture's, shapes that enclose no
    area. `single`: each shape is to be an instance of its own, so a group_id raises."""
    by_zip: dict[int, list[Picture]] = {}
    for p in pictures:
        by_zip.setdefault(id(p.archive), []).append(p)
    docs: dict[str, dict] = {}
    for group in by_zip.values():
        z = group[0].archive
        keys = {p.note.filename: (z.url, p.note.filename, p.note.CRC, p.note.file_size) for p in group}
        for info in z.runs([p.note for p in group if keys[p.note.filename] not in _NOTES], None):
            _NOTES[keys[info.filename]] = _document(z.zip.read(info), f"{z.url}::{info.filename}")
        docs.update((p.name, _NOTES[keys[p.note.filename]]) for p in group)
    other = [(p, docs[p.name]) for p in pictures
             if (docs[p.name]["imageHeight"], docs[p.name]["imageWidth"]) != (p.h, p.w)]
    if other:
        listed = "; ".join(f"{p.note.filename} declares {d['imageHeight']}x{d['imageWidth']} and {p.member} is "
                           f"{p.h}x{p.w}" for p, d in other[:LISTED])
        raise ValueError(
            f"{len(other)} of the {len(pictures)} JSON files declare an imageHeight x imageWidth that is not the "
            f"size in their picture's header (height x width): {listed}"
            + (f"; ... ({len(other)} in all)" if len(other) > LISTED else "")
            + ". A file's outlines are in the pixels of the grid it declares, so they do not lie on these pictures "
            "as they are, and this snippet scales nothing. Leave the pictures out with params.exclude, in the raw "
            "and in its labels alike")
    shapes: list[list[Shape]] = []
    types: Counter = Counter()
    first: dict[str, str] = {}
    empty: list[str] = []
    for p in pictures:
        doc, where = docs[p.name], f"{p.archive.url}::{p.note.filename}"
        mine = []
        for n, s in enumerate(doc["shapes"], 1):
            if not isinstance(s, dict) or not isinstance(s.get("label"), str):
                raise ValueError(f"{where}: shape {n} is not an object with a label")
            kind, pts = str(s.get("shape_type") or "polygon"), _points(s)
            if kind in NO_AREA or (kind == "polygon" and pts is not None and len(pts) < 3):
                empty.append(f"shape {n} of {p.note.filename} ({_quoted(s['label'])}, a {kind} with "
                             f"{0 if pts is None else len(pts)} of its points)")
                continue
            if kind not in KINDS:
                types[kind] += 1
                first.setdefault(kind, f"shape {n} of {p.note.filename}")
                continue
            if single and s.get("group_id") is not None:
                raise ValueError(f"{where}: shape {n} has group_id {s['group_id']!r}: shapes grouped into one "
                                 "instance are not read with read 'instance', which gives each shape its own id")
            mine.append(_shape(s, n, where))
        if len(doc["shapes"]) > 65535:
            raise ValueError(f"{where}: {len(doc['shapes'])} shapes exceed uint16 ids")
        shapes.append(mine)
    if types:
        raise ValueError("the JSON files hold shapes this snippet does not fill: "
                         + ", ".join(f"{n} of shape_type {t!r} (e.g. {first[t]})" for t, n in types.most_common())
                         + f"; it fills the shape types {KINDS}. Leave such files out with params.exclude (their "
                         "pictures, in the raw and in its labels alike)")
    if empty and not skip_no_area:
        raise ValueError(f"{len(empty)} shapes of the {len(pictures)} JSON files enclose no area, so no pixel is "
                         f"theirs: {'; '.join(empty[:LISTED])}"
                         + (f"; ... ({len(empty)} in all)" if len(empty) > LISTED else "")
                         + f". A polygon of one or two points is an outline that was begun and saved; {NO_AREA} "
                         "mark a place or a line. params.skip_no_area: true leaves them out and fills the other "
                         "shapes, which keep their numbers; where a line or a point is the annotation of a "
                         "structure, that drops it, and another reader has to draw it")
    return shapes


def _label_ids(classes: object, shapes: list[list[Shape]], pictures: list[Picture]) -> dict[str, int]:
    """Label -> class id from params.classes, which must name every label of the JSONs read."""
    count: Counter = Counter(s.label for mine in shapes for s in mine)
    files: Counter = Counter(label for mine in shapes for label in {s.label for s in mine})
    offered = (f"the {len(pictures)} JSON files hold {sum(count.values())} shapes with the labels "
               + ", ".join(f"{_quoted(label)} ({n} shapes in {files[label]} files)" for label, n in count.most_common())
               + " (written as JSON strings, which a YAML binding takes as they are)")
    how = ("params.classes lists the labels in class id order (id = position, from 1); an entry is a label, or a "
           "list of labels that are one class under several spellings and get one id, e.g. "
           "[[\"A\", \"a\"], \"B\"]")
    if classes is None:
        raise ValueError(f"read 'semantic' needs params.classes: {how}; {offered}")
    entries = [[e] if isinstance(e, str) else e for e in classes] if isinstance(classes, list) else []
    names = [label for e in entries if isinstance(e, list) for label in e]
    if (not entries or not all(isinstance(e, list) and e for e in entries)
            or not all(isinstance(label, str) and label for label in names) or len(set(names)) != len(names)):
        raise ValueError(f"params.classes is {classes!r}: {how}, no label twice; {offered}")
    ids = {label: i for i, e in enumerate(entries, 1) for label in e}
    missing = [label for label in count if label not in ids]
    if missing:
        raise ValueError(f"params.classes does not name the labels {', '.join(_quoted(m) for m in missing)}: {how}; "
                         f"{offered}")
    return ids


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    read, glob, exclude, canvas = p.get("read"), p.get("glob"), p.get("exclude"), p.get("canvas")
    skip_larger, skip_fitting, staged = p.get("skip_larger", False), p.get("skip_fitting"), p.get("staged", False)
    classes, skip_no_area, count = p.get("classes"), p.get("skip_no_area", False), p.get("count")
    if read not in READS:
        raise ValueError(f"params.read must be one of {READS}, got {read!r}: 'image' reads the pictures as zcyx "
                         "uint8, R, G, B along c, a grey picture as R = G = B; 'grey' reads pictures that are all "
                         "grey as zyx uint8; 'instance' fills each shape of a picture's JSON with its 1-based "
                         "number in the file and 'semantic' with the id params.classes gives its label (zyx uint16)")
    for key, value in (("glob", glob), ("exclude", exclude)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as 'set/train/*', got {value!r}")
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if _size(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_size(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    for key, value in (("skip_larger", skip_larger), ("staged", staged), ("skip_no_area", skip_no_area)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if classes is not None and read != "semantic":
        raise ValueError(f"params.classes gives the class ids of read 'semantic'; drop it for read {read!r}")
    if skip_no_area and read in ("image", "grey"):
        raise ValueError(f"params.skip_no_area is about the shapes of a label; drop it for read {read!r}")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures and their LabelMe JSONs, and "
                         "params.glob the pictures inside it")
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
            raise ValueError("params.glob is required: the member name pattern of the pictures, such as "
                             "'set/train/*' (the letters of a pattern match in their own case only; a match that "
                             "ends .json is an annotation and never a plane, so the pattern may match the JSONs "
                             f"too); {url} has {_folders(z.zip)}")
        pairs = _pairs(z, glob, exclude)
        pictures, refused = _measure(z, pairs)
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(pairs)} files of {url} that params.glob chooses, {len(refused)} are not "
                             f"pictures this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". A file is a TIFF or a JPEG by its first bytes, whatever its name. Choose "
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
                         f"{_fill_share(chosen, (H, W))} of the array lies outside the pictures)")
    if read == "image":
        return _Planes(chosen, (H, W), True, None, None)
    if read == "grey":
        colour = [i for i in chosen if i.samples != 1]
        if colour:
            raise ValueError(
                f"read 'grey' gives the one sample of a grey picture, and {len(colour)} of the {len(chosen)} pictures "
                f"of this array are colour, with three samples a pixel: {[i.member for i in colour[:LISTED]]}"
                + (f" ... ({len(colour)} in all)" if len(colour) > LISTED else "")
                + f"; the array holds {_formats(chosen)}. read 'image' gives them all as R, G, B, the grey ones as "
                "R = G = B; or keep the colour pictures out of this array with the size params or params.exclude "
                "and bind them as another, with read 'image'")
        return _Planes(chosen, (H, W), False, None, None)

    # every JSON the glob chooses is read, so that the classes are those of the whole set and one list of classes
    # serves every size class of a binding
    shapes = dict(zip((i.name for i in found), _annotations(found, skip_no_area, read == "instance")))
    mine = [shapes[i.name] for i in chosen]
    if read == "instance":
        return _Planes(chosen, (H, W), False, mine, [[s.number for s in m] for m in mine])
    ids = _label_ids(classes, [shapes[i.name] for i in found], found)
    return _Planes(chosen, (H, W), False, mine, [[ids[s.label] for s in m] for m in mine])
