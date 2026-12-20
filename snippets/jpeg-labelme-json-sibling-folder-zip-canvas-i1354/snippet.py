"""8 bit JPEG pictures of differing height and width in one folder of a zip, and the LabelMe / AnyLabeling JSON of
each in another folder under the same file name (`images/a_1.jpg` with `masks/a_1.json`): either the pictures
(`read: image`, `zcyx` uint8 with R, G, B along c) or the JSONs' shapes filled on the same planes (`read: instance`
or `semantic`, `zyx` uint16), one picture per z plane on a canvas the binding gives.

`params.glob` chooses the pictures and `params.masks` the JSONs, both as patterns over the zip's member names. A
picture and a JSON are a pair when their file names, without folders and extension, are the same; the order of the
two lists plays no part. A picture without a JSON, or with a JSON whose shapes list is empty, is no plane, of
the pictures or of the labels, and only when the binding states how many there are of each (`unpaired`, `empty`):
any other number fails the open and names them, so a missing annotation is never an all-background label plane.
The planes, their order (by picture member name, digit runs as numbers) and their
place on the canvas are the same for every `read`, so plane k of a label is the JSON of plane k's picture: bind
the raw and its labels with the same urls, glob, masks, exclude, unpaired, empty, canvas and skip params.

An array has one shape, so every plane is `params.canvas` (height, width). A picture's pixels, or the shapes of its
JSON, sit unchanged in the centre of the plane, the picture's first row at (height - h) // 2 and its first column
at (width - w) // 2; the rest of the plane is 0. Nothing is cropped or resampled. Pictures larger than the canvas
can be left out (`skip_larger`) and pictures that fit a smaller size left to another array (`skip_fitting`), which
binds one glob as size classes.

A picture is a JPEG by its first bytes, 8 bits a sample, of three components (given as R, G, B) or one (grey,
given as R = G = B). A shape is a `polygon` (its points), a `rectangle` (the box between two corners, or its four
corners) or a `circle` (its centre and a point on it), filled over the pixels whose centres lie inside it, largest
first, so a shape drawn inside another stays visible. A JSON's outlines are in the pixels of the grid it declares,
`imageHeight` x `imageWidth`; a label's open fails where that is not the size in the picture's header.

`open_array` reads the zip's directory, the header of every picture that has a JSON and each of those JSONs, for
the pictures as for the labels, so the planes, sizes, shape types and labels are known and checked before any plane
is asked for. `read` decodes
the pictures of the planes it is asked for, or fills the shapes that meet the region.
"""
import json
import re
from collections import Counter
from collections.abc import Iterator
from fnmatch import fnmatchcase
from typing import BinaryIO, NamedTuple
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = ("image", "instance", "semantic")
SOI = b"\xff\xd8"           # a JPEG's first two bytes
# the JPEG frame headers SOF0 to SOF15, which hold the size; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC) are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})    # JPEG markers with no length field: TEM, RSTn, SOI
KINDS = ("polygon", "rectangle", "circle")      # the shape_type values that enclose an area this snippet fills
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
    """One z plane: a JPEG member of a zip, what its header states, and the JSON that annotates it."""
    archive: _Zip
    info: ZipInfo
    note: ZipInfo           # the member params.masks chooses that has the picture's file name
    h: int
    w: int
    samples: int            # the components its frame header states: 3 (colour) or 1 (grey)

    @property
    def member(self) -> str:
        return self.info.filename

    @property
    def name(self) -> str:
        return f"{self.archive.url}::{self.info.filename}"



class Shape(NamedTuple):
    """One shape of a JSON, in the pixels of its picture."""
    label: str
    round: bool             # a circle: `points` is [[cx, cy], [rx, ry]], the radii along x and y
    points: np.ndarray      # else the closed outline, (N, 2) float64 of x, y
    area: float
    box: tuple[float, float, float, float]      # x0, y0, x1, y1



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


def _measure(z: _Zip, pairs: list[tuple[ZipInfo, ZipInfo]]) -> tuple[list[Picture], dict[str, str]]:
    """Each (picture member, its JSON) as a Picture with the (height, width, components) of its frame header; and,
    by member name, what each member is that is no JPEG this snippet reads. The frame header is looked for in the
    first HEAD bytes; a JPEG that has it later, behind an EXIF block or a colour profile, is read whole."""
    stated: dict[str, tuple[int, int, int]] = {}
    refused: dict[str, str] = {}

    def state(info: ZipInfo, data: bytes, whole: bool) -> bool:
        """Notes what `data`, the start of the member or all of it, says the member is; False when it takes the
        whole member to say."""
        try:
            if not data.startswith(SOI):
                raise _NotRead(f"is not a JPEG: its first bytes are {data[:8]!r}")
            found = _jpeg_header(data)
            if found is None and not whole:
                return False
            if found is None:
                raise _NotRead(f"is a JPEG that ends after {len(data)} bytes, before a frame header (SOF)")
            stated[info.filename] = found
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
    """The picture decoded whole: (height, width, 3) uint8, R, G, B as the decoder converts them from the file's
    YCbCr, a grey picture's one sample as all three."""
    data = picture.archive.read(picture.info)
    name, h, w = picture.name, picture.h, picture.w
    if not data.startswith(SOI):
        raise ValueError(f"{name}: a JPEG at open, now a file that starts {data[:8]!r}")
    try:
        img = np.asarray(imagecodecs.jpeg_decode(data))
    except MemoryError:
        raise
    except Exception as e:      # whatever the decoder raises for a file that is cut short or damaged
        raise ValueError(f"{name}: a JPEG by its first bytes and its header, but it cannot be decoded: "
                         f"{type(e).__name__}: {e}") from e
    if img.ndim == 2:
        img = img[:, :, None]
    if img.dtype != np.uint8 or img.shape != (h, w, picture.samples):
        raise ValueError(f"{name}: decoded as {img.dtype} {img.shape}, but its header gives {h}x{w} (height x "
                         f"width) with {picture.samples} components of 8 bits")
    return img if picture.samples == 3 else np.broadcast_to(img, (h, w, 3))        # grey: R = G = B


def _quoted(label: str) -> str:
    """A label as a JSON string, which is a YAML string as well: letters outside ASCII are written as escapes
    ("ABO\\u2083"), so a label can be copied into a binding whatever it holds."""
    return json.dumps(label)


def _shape(s: object, n: int, scale: tuple[float, float], where: str) -> Shape:
    """Shape `n` of a JSON as a Shape in the pixels of its picture: its points times `scale` (along x, along y)."""
    if not isinstance(s, dict) or not isinstance(s.get("label"), str):
        raise ValueError(f"{where}: shape {n} is not an object with a label")
    label, kind = s["label"], s.get("shape_type") or "polygon"      # files older than shape_type hold polygons
    where = f"{where}: shape {n} ({_quoted(label)})"
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError):
        pts = np.zeros(0)
    if pts.ndim != 2 or pts.shape[1] != 2 or not np.isfinite(pts).all():
        raise ValueError(f"{where}: its points are not a list of finite [x, y] pairs")
    if kind == "circle":        # the centre and a point on the circle, as labelme draws it
        if len(pts) != 2 or not np.hypot(*(pts[1] - pts[0])) > 0:
            raise ValueError(f"{where} is not a circle of a centre and another point on it: {pts.tolist()}")
        centre, radii = pts[0] * scale, np.hypot(*(pts[1] - pts[0])) * np.asarray(scale)
        return Shape(label, True, np.stack([centre, radii]), float(np.pi * radii[0] * radii[1]),
                     (*(centre - radii), *(centre + radii)))
    if kind == "rectangle" and len(pts) == 2:       # two opposite corners, in any order
        (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)
        pts = np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]])
    if len(pts) < 3 or (kind == "rectangle" and len(pts) != 4):
        raise ValueError(f"{where} is a {kind} of {len(pts)} points, not an outline: a polygon has 3 or more, a "
                         "rectangle 2 opposite corners or its 4 corners")
    pts = pts * scale
    x, y = pts[:, 0], pts[:, 1]
    area = abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2
    return Shape(label, False, pts, area, (float(x.min()), float(y.min()), float(x.max()), float(y.max())))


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
    """bool (y1 - y0, x1 - x0): the pixels whose centres lie in or on the ellipse about points[0] with the radii
    points[1] along x and y (equal: a circle)."""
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
    """How many of the pictures are colour JPEGs and how many grey ones."""
    grey = sum(p.samples == 1 for p in pictures)
    return f"{len(pictures)} JPEG" + f" ({grey} of them grey)" * bool(grey)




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
    """One picture per z plane, in the centre of a canvas of zeros: its pixels (R, G, B along c), or the shapes of
    its JSON. What lies under a region is made when the region is read; the last picture decoded is kept, so the
    channels and the patches of one picture cost one decoding."""
    access = "plane"            # one file per z plane: a y/x region that meets the picture costs the whole file
    voxel_size_nm = None        # a LabelMe JSON has no pixel size, and the density a JPEG states is a print size

    def __init__(self, pictures: list[Picture], canvas: Size, shapes: list[list[Shape]] | None,
                 values: list[list[int]] | None):
        self._pictures, self._canvas, self._shapes, self._values = pictures, canvas, shapes, values
        self.axes = "zcyx" if shapes is None else "zyx"
        self.shape = (len(pictures), *((3,) if shapes is None else ()), *canvas)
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
        cs = np.arange(3)[c] if self._shapes is None else np.int64(0)
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + picture.h), (cols >= left) & (cols < left + picture.w)
        out = np.zeros((len(chans), len(rows), len(cols)), self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            r, q = rows[on_y] - top, cols[on_x] - left      # the picture's own rows and columns under the region
            where = np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))
            if self._shapes is None:
                out[where] = np.moveaxis(self._decoded(k)[np.ix_(r, q, chans)], 2, 0)
            else:
                r0, q0 = int(r.min()), int(q.min())
                box = _paint(self._shapes[k], self._values[k], r0, int(r.max()) + 1, q0, int(q.max()) + 1)
                out[where] = box[np.ix_(r - r0, q - q0)][None]
        return out[tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))]

    def _decoded(self, k: int) -> np.ndarray:
        """File k decoded, (h, w, 3) RGB."""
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
    """A member's file name without its folders and its extension: 'a/images/b.c.jpg' -> 'b.c'."""
    file = member.rpartition("/")[2]
    return file.rpartition(".")[0] if "." in file.strip(".") else file


def _some(names: list[str]) -> str:
    return f"{names[:LISTED]}" + (f" ... ({len(names)} in all)" if len(names) > LISTED else "")


def _pairs(z: _Zip, glob: str, masks: str, exclude: str | None, unpaired: int) -> list[tuple[ZipInfo, ZipInfo]]:
    """The picture members params.glob chooses that have a JSON among those params.masks chooses, in plane order,
    each with that JSON. They are paired by file name without folders and extension, never by their place in the
    two lists. The pictures without a JSON must be `unpaired` in number, and are left out."""
    # a name the directory lists twice is read as zipfile reads it, from its last entry
    members = {i.filename: i for i in z.zip.infolist() if not i.is_dir()}
    kept = [n for n in members if not (exclude is not None and fnmatchcase(n, exclude))]
    pictures = sorted((n for n in kept if fnmatchcase(n, glob)), key=_natural)
    notes = sorted(n for n in kept if fnmatchcase(n, masks))
    left = f" and not params.exclude {exclude!r}" if exclude is not None else ""
    for key, pattern, names in (("glob", glob, pictures), ("masks", masks, notes)):
        if not names:
            raise ValueError(f"no member of {z.url} matches params.{key} {pattern!r}{left}; the zip has "
                             f"{_folders(z.zip)}")
    both = sorted(set(pictures) & set(notes))
    if both:
        raise ValueError(f"{z.url}: {len(both)} members match params.glob {glob!r} and params.masks {masks!r} "
                         f"alike: {_some(both)}; glob chooses the JPEG pictures and masks their JSONs, e.g. "
                         "'*/images/*.jpg' and '*/masks/*.json'")
    for key, names in (("glob", pictures), ("masks", notes)):
        seen = Counter(_stem(n) for n in names)
        twice = [n for n in names if seen[_stem(n)] > 1]
        if twice:
            raise ValueError(f"{z.url}: {len(twice)} of the {len(names)} members params.{key} chooses share a file "
                             f"name (without folders and extension) with another one: {_some(twice)}. A picture "
                             "and its JSON are paired by that name, so it has to be one file's on each side: bind "
                             "one array per folder, or leave files out with params.exclude")
    by_stem = {_stem(n): n for n in notes}
    stems = {_stem(n) for n in pictures}
    alone = [n for n in pictures if _stem(n) not in by_stem]
    orphans = [n for n in notes if _stem(n) not in stems]
    if len(alone) != unpaired:
        raise ValueError(
            f"{z.url}: of the {len(pictures)} pictures params.glob chooses, {len(alone)} have no JSON of their "
            f"file name among the {len(notes)} files params.masks chooses"
            + (f": {_some(alone)}" if alone else "")
            + f", and params.unpaired says {unpaired}"
            + (" (0 when absent)" if not unpaired else "")
            + ". A picture and its JSON are paired by file name without folders and extension (images/a_1.jpg with "
            "masks/a_1.json). A picture without a JSON is left out of the array, for the pictures and for the "
            "labels alike, and only when the binding states how many there are, so that a missing JSON is noticed "
            f"and is never a plane without a label: params.unpaired: {len(alone)} leaves "
            + ("these" if alone else "none")
            + " out, the same on the raw and on its labels"
            + (f". {len(orphans)} JSON files have no picture and are no plane: {_some(orphans)}" if orphans else "")
            + (f". The zip has {_folders(z.zip)}" if len(alone) == len(pictures) else ""))
    return [(members[n], members[by_stem[_stem(n)]]) for n in pictures if _stem(n) in by_stem]


def _annotations(pictures: list[Picture], single: bool) -> list[list[Shape]]:
    """The shapes of each picture's JSON, in the picture's pixels. Every file is read and checked, and what does
    not fit is raised in one error for the whole set: a grid that is not the picture's, a shape type that
    encloses no area. `single`: each shape is to be an instance of its own, so a group_id raises."""
    by_zip: dict[int, list[Picture]] = {}
    for p in pictures:
        by_zip.setdefault(id(p.archive), []).append(p)
    docs: dict[str, dict] = {}
    for group in by_zip.values():
        z, notes = group[0].archive, {p.note.filename: p for p in group}
        for info in z.runs([p.note for p in group], None):
            where = f"{z.url}::{info.filename}"
            data = z.zip.read(info)
            try:
                doc = json.loads(data)
            except ValueError as e:
                raise ValueError(f"{where}: not a JSON file ({e}): it starts {data[:8]!r}") from None
            if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
                raise ValueError(f"{where}: a JSON file without a shapes list, not a LabelMe annotation")
            for key in ("imageHeight", "imageWidth"):
                if isinstance(doc.get(key), bool) or not isinstance(doc.get(key), int) or doc[key] <= 0:
                    raise ValueError(f"{where}: {key} is {doc.get(key)!r}, not an image size in pixels")
            doc.pop("imageData", None)          # the picture the file may embed is not read here
            docs[notes[info.filename].name] = doc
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
            "and in its labels alike, or have a snippet written that reads them")
    shapes: list[list[Shape]] = []
    types: Counter = Counter()
    first: dict[str, str] = {}
    for p in pictures:
        doc, where = docs[p.name], f"{p.archive.url}::{p.note.filename}"
        scale = (1.0, 1.0)      # a file's points are in the pixels of its picture
        mine = []
        for n, s in enumerate(doc["shapes"], 1):
            kind = (s.get("shape_type") or "polygon") if isinstance(s, dict) else None
            if kind is not None and kind not in KINDS:
                types[str(kind)] += 1
                first.setdefault(str(kind), f"shape {n} of {p.note.filename}")
                continue
            if single and isinstance(s, dict) and s.get("group_id") is not None:
                raise ValueError(f"{where}: shape {n} has group_id {s['group_id']!r}: shapes grouped into one "
                                 "instance are not read with read 'instance', which gives each shape its own id")
            mine.append(_shape(s, n, scale, where))
        if len(mine) > 65535:
            raise ValueError(f"{where}: {len(mine)} shapes exceed uint16 ids")
        shapes.append(mine)
    if types:
        raise ValueError("the JSON files hold shapes that enclose no area this snippet fills: "
                         + ", ".join(f"{n} of shape_type {t!r} (e.g. {first[t]})" for t, n in types.most_common())
                         + f"; it fills the shape types {KINDS} and leaves nothing out of a file. Leave such files "
                         "out with params.exclude (their pictures, in the raw and in its labels alike)")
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
    read, glob, masks, exclude, canvas = p.get("read"), p.get("glob"), p.get("masks"), p.get("exclude"), p.get("canvas")
    skip_larger, skip_fitting, staged = p.get("skip_larger", False), p.get("skip_fitting"), p.get("staged", False)
    classes, unpaired, empty, count = p.get("classes"), p.get("unpaired", 0), p.get("empty", 0), p.get("count")
    if read not in READS:
        raise ValueError(f"params.read must be one of {READS}, got {read!r}: 'image' reads the pictures (zcyx uint8, "
                         "R, G, B along c), 'instance' fills each shape of a picture's JSON with its 1-based "
                         "number in the file and 'semantic' with the id params.classes gives its label (zyx uint16)")
    for key, value in (("glob", glob), ("masks", masks), ("exclude", exclude)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"params.{key} must be a member name pattern such as '*/cells/images/*.jpg', got "
                             f"{value!r}")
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
    if not isinstance(unpaired, int) or isinstance(unpaired, bool) or unpaired < 0:
        raise ValueError(f"params.unpaired must be a whole number, 0 or more, got {unpaired!r}: the number of "
                         "pictures params.glob chooses that have no JSON among those of params.masks")
    if not isinstance(empty, int) or isinstance(empty, bool) or empty < 0:
        raise ValueError(f"params.empty must be a whole number, 0 or more, got {empty!r}: the number of pictures "
                         "whose JSON has an empty shapes list")
    for key, value in (("skip_larger", skip_larger), ("staged", staged)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if classes is not None and read != "semantic":
        raise ValueError(f"params.classes gives the class ids of read 'semantic'; drop it for read {read!r}")
    if not src.urls:
        raise ValueError("no urls: each url names a zip that holds the pictures and their LabelMe JSONs; "
                         "params.glob chooses the pictures inside it and params.masks the JSONs")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the patterns "
                             "for the pictures and the JSONs inside it go in params.glob and params.masks")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    found: list[Picture] = []
    for url in urls:
        z = _Zip(url, io, staged)
        if glob is None or masks is None:
            raise ValueError("params.glob and params.masks are required: the member name patterns of the JPEG "
                             "pictures and of their LabelMe JSONs, such as '*/cells/images/*.jpg' and "
                             "'*/cells/masks/*.json' (`*` also crosses `/`; the letters of a pattern match in their "
                             f"own case only); {url} has {_folders(z.zip)}")
        pairs = _pairs(z, glob, masks, exclude, unpaired)
        pictures, refused = _measure(z, pairs)
        if refused:
            listed = "; ".join(f"{n} {why}" for n, why in list(refused.items())[:LISTED])
            raise ValueError(f"of the {len(pairs)} files of {url} that params.glob chooses and that have a JSON, "
                             f"{len(refused)} are not pictures this snippet reads: {listed}"
                             + (f"; ... ({len(refused)} in all)" if len(refused) > LISTED else "")
                             + ". A picture is a JPEG by its first bytes, 8 bits a sample, of three components or "
                             "one. Choose a params.glob that does not match the others, or leave them out with "
                             "params.exclude (a pattern over member names); the other "
                             f"{len(pictures)} are {_formats(pictures) if pictures else '-'}")
        found += pictures

    # the JSON of every picture the patterns pair is read, for the pictures as for the labels: which pictures are
    # planes depends on it, and the classes are then those of the whole set, so one list serves every size class
    shapes = dict(zip((i.name for i in found), _annotations(found, read == "instance")))
    bare = [i for i in found if not shapes[i.name]]
    if len(bare) != empty:
        raise ValueError(
            f"of the {len(found)} pictures that have a JSON, {len(bare)} have one whose shapes list is empty"
            + (f": {_some([i.note.filename for i in bare])}" if bare else "")
            + f", and params.empty says {empty}"
            + (" (0 when absent)" if not empty else "")
            + ". Such a JSON outlines nothing, so its plane would be a picture whose label is all background. The "
            "picture is left out of the array instead, for the pictures and for the labels alike, and only when "
            f"the binding states how many there are: params.empty: {len(bare)} leaves "
            + ("these" if bare else "none")
            + " out, the same on the raw and on its labels")
    found = [i for i in found if shapes[i.name]]
    if not found:
        raise ValueError(f"no picture is left: the JSON of each of the {len(bare)} paired pictures has an empty "
                         "shapes list")

    rest = found
    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [i for i in found if not any(i.h <= s[0] and i.w <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f"; of the {len(found)} pictures with a JSON that has shapes, {len(found) - len(rest)} fit "
                f"params.skip_fitting {fitting} and are left out")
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
        raise ValueError(f"params.count is {count}, but the urls, params.glob, params.masks and the size params "
                         f"choose {len(chosen)} pictures (of {len(found)} that have a JSON with shapes; on canvas "
                         f"{H}x{W} {_fill_share(chosen, (H, W))} of the array lies outside the pictures)")
    if read == "image":
        return _Planes(chosen, (H, W), None, None)

    mine = [shapes[i.name] for i in chosen]
    if read == "instance":
        return _Planes(chosen, (H, W), mine, [list(range(1, len(m) + 1)) for m in mine])
    ids = _label_ids(classes, [shapes[i.name] for i in found], found)
    return _Planes(chosen, (H, W), mine, [[ids[s.label] for s in m] for m in mine])
