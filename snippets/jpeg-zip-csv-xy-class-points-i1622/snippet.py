"""Headerless comma-separated point tables with a class, one per JPEG image of the same zip and named by the
image's stem, as a class label on the planes of those images.

    annotations/test/cell/538.csv    58,878,1      one point per line 'x,y,class': three whole numbers with commas
                                     112,860,1     between them; x the pixel column, y the pixel row, class a class
                                     235,689,2     id. No header line, no image size
    images/test/cell/538.jpg         the image the table annotates: same stem, another folder of the same zip

The url is the zip. `images` is the member glob of the images and `points` that of the tables: the planes are the
images in name order (the order in which a reader of the same glob stacks them), each plane holding the table of
its image's stem, and the grid is the height and width in the first image's JPEG frame header. What x and y count
from (`origin`) and which class ids the tables may hold (`classes`) come from the binding. The label is uint8: 0
where no point is, a point's class id as the file stores it at its pixel. A table without a line is an image
without points. See README.md."""
import re
import struct
from fnmatch import fnmatchcase

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "jpeg-zip-csv-xy-class-points-i1622"
MAX_TEXT = 4 << 20          # bytes of the longest table read (the example's are 0 to 6,999 bytes)
MAX_CLASS = int(np.iinfo(np.uint8).max)
POINT = re.compile(r"([+-]?\d+)[ \t]*,[ \t]*([+-]?\d+)[ \t]*,[ \t]*([+-]?\d+)")
ORIGINS = (0, 1)
JPEG = b"\xff\xd8"
HEAD = 1 << 16              # bytes of an image read for its frame header; the whole file where that is too few
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}     # the frame headers: height and width follow


class _Points:
    """One table per z plane on a (ny, nx) grid: 0 where no point is, else the point's class id."""
    axes = "zyx"
    access = "plane"            # one table per z plane, read whole whatever part of the plane is asked for
    voxel_size_nm = None        # the tables state no pixel size, and a JPEG's JFIF density is a print size

    def __init__(self, io: IO, urls: list[str], grid: tuple[int, int], classes: list[int], origin: int):
        self._io, self._urls, self._classes, self._origin = io, urls, classes, origin
        self.shape = (len(urls), *grid)
        self.dtype = np.dtype(np.uint8)
        self._tables: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}   # plane -> rows, columns, classes

    def table(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points of plane k that the label holds: pixel rows, pixel columns and class ids. Read once. A class
        id outside params.classes, a point outside the grid and two points of different classes in one pixel
        raise; nothing is clipped. Several points of one class in one pixel are one mark."""
        if k not in self._tables:
            url = self._urls[k]
            x, y, c, lines = _parse(_text(self._io, url), url)
            ny, nx = self.shape[1:]
            other = np.flatnonzero(~np.isin(c, self._classes))
            if other.size:
                i = int(other[0])
                raise ValueError(
                    f"{url}: {other.size} of its {c.size} points have a class id that is not in params.classes "
                    f"{self._classes}; the first is line {int(lines[i])}, '{int(x[i])},{int(y[i])},{int(c[i])}'. "
                    f"{_holds(x, y, c)}. The label holds the ids as the files store them, and a class the binding "
                    "does not name is not written: name every id the files hold (0 cannot be one, it is the "
                    "label's value for no point)")
            rows, cols = y - self._origin, x - self._origin
            outside = np.flatnonzero((rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx))
            if outside.size:
                i = int(outside[0])
                raise ValueError(
                    f"{url}: {outside.size} of its {c.size} points are outside its image, {nx} wide and {ny} high, "
                    f"with origin {self._origin}; the first is line {int(lines[i])}, "
                    f"'{int(x[i])},{int(y[i])},{int(c[i])}'. {_holds(x, y, c)}. {_fits(x, y, ny, nx)}. Nothing is "
                    "clipped")
            _, first, back = np.unique(rows * nx + cols, return_index=True, return_inverse=True)
            clash = np.flatnonzero(c != c[first[back]])
            if clash.size:
                i = int(clash[0])
                j = int(first[back[i]])
                raise ValueError(
                    f"{url}: lines {int(lines[j])} and {int(lines[i])} put points of the classes {int(c[j])} and "
                    f"{int(c[i])} in one pixel ('{int(x[i])},{int(y[i])}'), and a pixel of the label holds one "
                    f"class id; {clash.size} point(s) of the file are so. This snippet does not choose between them")
            first.sort()        # the first point of each pixel, in file order
            self._tables[k] = rows[first], cols[first], c[first].astype(np.uint8)
        return self._tables[k]

    def _plane(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The region (ys, xs) of plane k: only the points inside it are placed."""
        ny, nx = self.shape[1:]
        rows, cols, ids = self.table(k)
        at_y, shape_y = _positions(ny, ys)
        at_x, shape_x = _positions(nx, xs)
        out = np.zeros((int(np.prod(shape_y, dtype=int)), int(np.prod(shape_x, dtype=int))), np.uint8)
        py, px = at_y[rows], at_x[cols]
        inside = (py >= 0) & (px >= 0)
        out[py[inside], px[inside]] = ids[inside]
        return out.reshape(shape_y + shape_x)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        zs = np.arange(self.shape[0])[region.get("z", slice(None))]     # IndexError when out of range, as numpy
        if zs.ndim == 0:
            return self._plane(int(zs), ys, xs)
        if not zs.size:
            return np.zeros((0,) + _positions(self.shape[1], ys)[1] + _positions(self.shape[2], xs)[1], np.uint8)
        return np.stack([self._plane(int(k), ys, xs) for k in zs])


def _positions(n: int, sel: int | slice) -> tuple[np.ndarray, tuple[int, ...]]:
    """For an axis of length n and what a region asks of it: per index of the axis its place in the result (-1:
    not asked for), and the result's shape along the axis (() for a single index)."""
    asked = np.arange(n)[sel]
    at = np.full(n, -1, np.int64)
    at[asked] = np.arange(asked.size).reshape(asked.shape)
    return at, asked.shape


def _holds(x: np.ndarray, y: np.ndarray, c: np.ndarray) -> str:
    """What a table says about itself: its points, the range of x and of y, and its class ids with their counts."""
    if not c.size:
        return "The file has no points"
    ids, counts = np.unique(c, return_counts=True)
    classes = ", ".join(f"{int(i)}: {int(n)}" for i, n in zip(ids, counts))
    return (f"The file has {c.size} points, x from {int(x.min())} to {int(x.max())}, y from {int(y.min())} to "
            f"{int(y.max())}, and the class ids (id: points) {classes}")


def _fits(x: np.ndarray, y: np.ndarray, ny: int, nx: int) -> str:
    """Which origins put every point of a table on a (ny, nx) grid."""
    fit = [str(o) for o in ORIGINS
           if ((y - o >= 0) & (y - o < ny) & (x - o >= 0) & (x - o < nx)).all()]
    if not fit:
        return ("Neither origin 0 nor 1 puts every point of this file on its image: the points were not marked on "
                "it (params.images names other images than the tables annotate), or the columns are not x, y")
    return f"Every point of this file is on its image with origin {' or '.join(fit)}; the other files may narrow that"


def _stem(member: str) -> str:
    """What pairs a table with its image: the file name without its folders and its last extension."""
    base = member.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0] if "." in base[1:] else base


def _folders(names: list[str]) -> str:
    """What a zip offers: its folders, each with the number of files directly in it by extension."""
    count: dict[str, dict[str, int]] = {}
    for n in names:
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            ext = "." + base.rsplit(".", 1)[1] if "." in base[1:] else "(no extension)"
            by = count.setdefault(folder + "/" if folder else "(top level)", {})
            by[ext] = by.get(ext, 0) + 1
    shown = [f"{folder} ({', '.join(f'{n} {ext}' for ext, n in sorted(by.items()))})"
             for folder, by in sorted(count.items())]
    return "; ".join(shown[:30]) + (f"; ... ({len(shown)} folders)" if len(shown) > 30 else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f", ... ({len(names)})" if len(names) > 5 else "")


def _bytes(io: IO, url: str, limit: int) -> bytes:
    """The first `limit` bytes of a member (all of it for -1): by range where it can be read so (a stored member),
    else from the staged file (a deflated member)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = io.fetch(url).open("rb")
    with fh:
        return fh.read(limit)


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _frame(data: bytes, url: str) -> tuple[int, int] | None:
    """(height, width) from the frame header of the JPEG that starts with `data`; None when `data` ends before it.
    Only the segments before the scan are walked; no pixel is decoded."""
    if data[:2] != JPEG:
        raise ValueError(f"{url}, the first file params.images names, is not a JPEG (starts with {data[:8]!r}); "
                         "the grid of the label is read from a JPEG frame header, and params.images is the glob of "
                         "the JPEG images the tables annotate")
    pos, orientation = 2, None
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{url}: not a JPEG segment at byte {pos}")
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:        # markers without a length
            pos += 2
            continue
        if marker in (0xD9, 0xDA):                                  # the end or a scan: no frame header before it
            raise ValueError(f"{url}: a JPEG without a frame header before its image data")
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker in SOF:
            if pos + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[pos + 5:pos + 9])
            if not (height and width):
                raise ValueError(f"{url}: its JPEG frame header gives {height} x {width} (height x width)")
            if orientation not in (None, 0, 1):
                raise ValueError(f"{url}: Exif orientation {orientation}, so the stored pixels are not the picture "
                                 "as it is shown, and the tables do not say which of the two their x and y are "
                                 "in; this snippet does not guess")
            return height, width
        if marker == 0xE1 and orientation is None:
            if pos + 2 + length > len(data):
                return None
            if data[pos + 4:pos + 10] == b"Exif\x00\x00":
                orientation = _orientation(data[pos + 10:pos + 2 + length])
        pos += 2 + max(length, 2)
    return None


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of a JPEG member, from its start, or from all of it where the start does not reach the
    frame header (a long Exif or colour profile)."""
    head = _bytes(io, url, HEAD)
    frame = _frame(head, url)
    if frame is None and len(head) == HEAD:
        frame = _frame(_bytes(io, url, -1), url)
    if frame is None:
        raise ValueError(f"{url}: a JPEG that ends before its frame header" if head else f"{url} is empty, not a JPEG")
    return frame


def _text(io: IO, url: str) -> str:
    """The whole text of one table."""
    b = _bytes(io, url, MAX_TEXT + 1)
    if len(b) > MAX_TEXT:
        raise ValueError(f"{url}: more than {MAX_TEXT} bytes; a point table is one short line per point and this "
                         "snippet reads no longer one")
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file (starts with {b[:16]!r}); params.points names the point tables, "
                         "texts of three whole numbers per line with commas between them") from None


def _parse(text: str, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """x, y and class id of every point, in file order, and the number of the line each is on. Blank lines are
    skipped, so a file without a line has no points; any other line that is not three whole numbers raises."""
    x, y, c, lines = [], [], [], []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = POINT.fullmatch(s)
        if m is None:
            raise ValueError(
                f"{url} line {i}: {s[:60]!r} is not a point 'x,y,class', three whole numbers with commas between "
                f"them (x the pixel column, y the pixel row, class a class id). {NAME} reads headerless tables of "
                "pixel positions with a class only: a header line, other separators, fewer or more columns and "
                "fractional coordinates are not read")
        x.append(int(m[1]))
        y.append(int(m[2]))
        c.append(int(m[3]))
        lines.append(i)
    return np.array(x, np.int64), np.array(y, np.int64), np.array(c, np.int64), np.array(lines, np.int64)


def _look(io: IO, urls: list[str]) -> str:
    """What the tables offer, for the error of a param that is missing or wrong: the first table that has points
    among the first five, with its first lines, its ranges of x and y and its class ids."""
    if not urls:
        return ""
    for k, url in enumerate(urls[:5]):
        try:
            text = _text(io, url)
            x, y, c, _ = _parse(text, url)
        except ValueError as e:
            return f" Of the {len(urls)} tables params.points names, {e}"
        if c.size:
            start = ", ".join(repr(s.strip()) for s in [s for s in text.splitlines() if s.strip()][:3])
            empty = f" (the {k} before it have no points)" if k else ""
            return (f" Of the {len(urls)} tables params.points names, {url.rsplit('::', 1)[-1]}{empty} starts with "
                    f"the lines {start}. {_holds(x, y, c)}; the other tables may hold more")
    return f" The first {min(len(urls), 5)} of the {len(urls)} tables params.points names have no points"


def _matches(names: list[str], pattern: object) -> list[str]:
    if not (isinstance(pattern, str) and pattern):
        return []
    return sorted(n for n in names if not n.endswith("/") and fnmatchcase(n, pattern))


def _paired(tables: list[str], images: list[str], points: str, pattern: str) -> list[str]:
    """The table of each image, in the images' order. Tables and images pair by stem, one for one."""
    by_stem: dict[str, str] = {}
    for kind, names in ((f"params.points {points!r} names", tables), (f"params.images {pattern!r} names", images)):
        seen: dict[str, str] = {}
        for n in names:
            if _stem(n) in seen:
                raise ValueError(f"{kind} two files of the stem {_stem(n)!r}, {seen[_stem(n)]} and {n}: a table "
                                 "and its image pair by file name without folders and extension, so a stem is "
                                 "one file; name one folder's files")
            seen[_stem(n)] = n
        if names is tables:
            by_stem = seen
    stems = {_stem(n) for n in images}
    bare = [n for n in images if _stem(n) not in by_stem]          # images without a table
    spare = [n for n in tables if _stem(n) not in stems]           # tables without an image
    if bare or spare:
        raise ValueError(
            f"the {len(tables)} tables of params.points {points!r} ({tables[0]} ... {tables[-1]}) and the "
            f"{len(images)} images of params.images {pattern!r} ({images[0]} ... {images[-1]}) do not pair one for "
            "one by stem: "
            + "; ".join(([f"{len(bare)} image(s) have no table: {_some(bare)}"] if bare else [])
                        + ([f"{len(spare)} table(s) have no image: {_some(spare)}"] if spare else []))
            + ". A missing table is not read as an image without points (an empty table is). Name the tables and "
              "images that pair (narrower globs), and bind the raw to the same images")
    return [by_stem[_stem(n)] for n in images]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"urls must name one zip, the one that holds the images and their point tables; got "
                         f"{len(src.urls)} urls. The patterns for the files inside it go in params.images and "
                         "params.points")
    url = src.urls[0]
    if "::" in url[max(url.find("/", url.find("://") + 3), 0):] or url.endswith("/"):
        raise ValueError(f"{url}: the url names the zip itself (no '::' and no directory); the patterns for the "
                         "images and tables inside it go in params.images and params.points")
    names = io.list(url)
    pattern, points, classes, origin, count = (src.params.get(k)
                                               for k in ("images", "points", "classes", "origin", "count"))
    images, tables = _matches(names, pattern), _matches(names, points)
    wrong = []
    for key, value, found, what in (("images", pattern, images, "JPEG images the tables annotate, e.g. "
                                     "'folder/images/*.jpg': it gives the planes, their order and the grid"),
                                    ("points", points, tables, "point tables, one per image and named by its "
                                     "stem, e.g. 'folder/points/*.csv'")):
        if not found:
            wrong.append(f"params.{key} must be the glob of the {what} (fnmatch over the zip's member names; '*' "
                         f"also crosses '/'); got {value!r}"
                         + (", which matches no member" if isinstance(value, str) and value else ""))
    if not (isinstance(classes, list) and classes and all(_whole(c) and 1 <= c <= MAX_CLASS for c in classes)
            and len(set(classes)) == len(classes)):
        wrong.append(f"params.classes must list the class ids the tables may hold (the third number of a line), "
                     f"each once, whole numbers from 1 to {MAX_CLASS}, e.g. [1, 2]; got {classes!r}. The label "
                     "holds an id as the file stores it and 0 where no point is, so 0 cannot be a class; a table "
                     "with an id that is not listed raises when it is read")
    if not (_whole(origin) and origin in ORIGINS):
        wrong.append(f"params.origin must be 0 (x and y are pixel indices from 0) or 1 (they count the first "
                     f"column and row as 1, and 1 is taken off both); got {origin!r}. The files do not say which: "
                     "a 0 in a file means 0, an x equal to the width or a y equal to the height means 1")
    if count is not None and not (_whole(count) and count >= 1):
        wrong.append(f"params.count must be the number of planes (images) as a positive whole number; got {count!r}")
    if wrong:
        raise ValueError("; ".join(wrong) + f". The zip has {_folders(names)}."
                         + _look(io, [f"{url}::{m}" for m in tables]))
    if count != len(images) and count is not None:
        raise ValueError(f"params.count is {count}, but params.images {pattern!r} matches {len(images)} members "
                         f"({images[0]} ... {images[-1]}) and params.points {points!r} matches {len(tables)}; the "
                         f"zip has {_folders(names)}")
    ordered = _paired(tables, images, points, pattern)
    return _Points(io, [f"{url}::{m}" for m in ordered], _grid(io, f"{url}::{images[0]}"), sorted(classes), origin)
