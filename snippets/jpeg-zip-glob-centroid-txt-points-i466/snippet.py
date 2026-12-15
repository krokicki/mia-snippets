"""JPEG images chosen by glob from the members of a zip, one image per z plane, or the points that a text table
beside each image holds for it, marked on the image's grid as 1-based point numbers.

Each url names one zip; `params.glob` picks the images inside it, sorted by member name. Without `params.points`
the array is the images (a colour JPEG's samples are the c axis). With `params.points`, the name of each image's
table in the image's own folder (`{stem}Lcentroids.txt`), the array is a label on the same planes: plane k holds
the points of image k's table, each at the pixel (floor(y), floor(x)) or in a disc of `params.radius` pixels.

A table is tab-separated text in one of two layouts, told apart by its first line:
  " \tX\tY" then "1\t409.500\t20.500" ...   a header line naming the columns X and Y (any others are not read)
  "51\t1877" ...                            no header line: two columns, x then y

`open_array` reads each zip's directory and the frame header of the first image (height, width, samples; nothing
is decoded). `read` decodes the images, or reads the tables, of the planes it needs, and refuses a plane whose
image has not the first image's size: `params.exclude` leaves such an image out, for an array of its own.
"""
from collections import Counter
from fnmatch import fnmatchcase
from math import floor, isfinite
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

STEM = "{stem}"             # in params.points: the image's file name without its folder and extension
MAX_RADIUS = 64             # keeps a squared distance inside uint16
MAX_POINTS = 65535          # uint16 point numbers
HEAD = 1 << 16              # bytes of an image read at a time until its frame header is found
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

File = tuple[ZipFile, str, str]     # open zip, its url, member name


def _url(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _base(member: str) -> str:
    return member.rpartition("/")[2]


def _frame(data: bytes, name: str) -> tuple[int, int, int] | None:
    """(height, width, samples) from the start-of-frame segment of a JPEG that starts with `data`, or None when
    `data` ends before that segment. Nothing is decoded."""
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        marker = data[pos + 1]
        if data[pos] != 0xFF or marker in (0x00, 0xD9, 0xDA):       # a scan or the end before any frame header
            break
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:              # markers without a length
            pos += 2
        elif marker not in SOF:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
        elif pos + 10 > len(data):
            return None
        else:
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3) or ny == 0 or nx == 0:
                raise ValueError(f"{name}: a {bits}-bit JPEG of {ny} x {nx} (height x width) with {ns} samples; "
                                 "this snippet reads 8-bit grey and three-sample JPEGs only")
            return ny, nx, ns
    else:
        return None
    raise ValueError(f"{name}: no JPEG start-of-frame segment before its image data")


def _header(f: File) -> tuple[int, int, int]:
    """(height, width, samples) of one image, from as much of the start of its member as holds the frame header."""
    with f[0].open(f[2]) as fh:
        data = fh.read(HEAD)
        while (frame := _frame(data, _url(f))) is None:
            more = fh.read(HEAD)
            if not more:
                raise ValueError(f"{_url(f)}: the file ends before a JPEG start-of-frame segment")
            data += more
    return frame


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if isfinite(value) else None


def _table(data: bytes, name: str) -> list[tuple[int, float, float]]:
    """(line number, x, y) per point of a table, in file order."""
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        text = data.decode("utf-8-sig")
    except ValueError as e:
        raise ValueError(f"{name} is not a text table (starts {data[:8]!r}): {e}") from None
    lines = [(i, line.split("\t")) for i, line in enumerate(text.splitlines(), start=1) if line.strip()]
    if not lines:
        return []
    first = lines[0][1]
    if all(_number(field) is not None for field in first):
        ix, iy, width, rows = 0, 1, 2, lines
        what = "two tab-separated numbers, x then y, as a table without a header line has them"
    else:
        header = [field.strip() for field in first]
        if header.count("X") != 1 or header.count("Y") != 1:
            raise ValueError(f"{name}: its first line names the columns {header}, not X and Y once each. A table "
                             "is tab-separated: a header line with the columns X and Y, or no header line and two "
                             "columns of numbers, x then y")
        ix, iy, width, rows = header.index("X"), header.index("Y"), len(header), lines[1:]
        what = f"{width} tab-separated fields with numbers in the columns X and Y of the header {header}"
    out = []
    for line, fields in rows:
        x, y = (_number(fields[ix]), _number(fields[iy])) if len(fields) == width else (None, None)
        if x is None or y is None:
            raise ValueError(f"{name} line {line}: {fields} is not {what}")
        out.append((line, x, y))
    return out


class _Planes:
    """One image per z plane, axes z[c]yx. Subclasses give `_plane(k)`: plane k as (Y, X) or (C, Y, X)."""

    def __init__(self, files: list[File], frame: tuple[int, int, int], nc: int, dtype: str):
        ny, nx, _ = frame
        self._files, self._frame = files, frame             # the first image's height, width and samples
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its regions are read in turn
        self.axes = "zcyx" if nc > 1 else "zyx"             # z is the image, also when there is only one
        self.shape = (len(files),) + ((nc,) if nc > 1 else ()) + (ny, nx)
        self.dtype = np.dtype(dtype)
        self.voxel_size_nm = None       # a JPEG's density is a print size, and the tables state none
        self.access = "plane"           # one file per plane: any y/x region costs that whole image or table

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes[1:])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cached(range(len(self._files))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._cached(k)[inner] for k in range(len(self._files))[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros(self.shape[1:], self.dtype)[inner]             # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _cached(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._plane(k))
        return self._last[1]

    def _plane(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _check(self, k: int, frame: tuple[int, int, int]) -> None:
        """Image k must have the first image's height, width and samples: an array has one shape."""
        if frame != self._frame:
            first, f = self._files[0], self._files[k]
            raise ValueError(f"{_url(f)} (plane {k}) is [height, width] {list(frame[:2])} with {frame[2]} "
                             f"sample(s), where the array's first image, {_base(first[2])!r}, is "
                             f"{list(self._frame[:2])} with {self._frame[2]}. An array has one shape: leave this "
                             f"image out with params.exclude (such as '*/{_base(f[2])}', the same in the raw and "
                             "in its labels) and bind it as a further array with a params.glob of its own")


class _Images(_Planes):
    def __init__(self, files: list[File], frame: tuple[int, int, int]):
        super().__init__(files, frame, frame[2], "uint8")

    def _plane(self, k: int) -> np.ndarray:
        """The decoded image of file k, which must have the first image's frame."""
        f = self._files[k]
        data = f[0].read(f[2])                              # zipfile inflates the member and checks its CRC
        frame = _frame(data, _url(f))
        if frame is None:
            raise ValueError(f"{_url(f)}: the file ends before a JPEG start-of-frame segment")
        self._check(k, frame)
        a = np.asarray(imagecodecs.jpeg_decode(data))
        shape = frame[:2] if frame[2] == 1 else frame
        if a.shape != shape or a.dtype != self.dtype:
            raise ValueError(f"{_url(f)}: decoded as {a.dtype} {a.shape}, not the uint8 {shape} of its frame header")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a


class _Points(_Planes):
    def __init__(self, files: list[File], tables: list[str], frame: tuple[int, int, int], radius: int):
        super().__init__(files, frame, 1, "uint16")
        self._tables = tables           # member name of each image's table
        d = np.arange(-radius, radius + 1, dtype=np.int32) ** 2
        self._radius, self._d2 = radius, (d[:, None] + d[None, :]).astype(np.uint16)

    def _plane(self, k: int) -> np.ndarray:
        """Plane k: every point of image k's table as its 1-based number in the table, at the pixel that holds it
        and at every pixel within `radius` of that one. A pixel in reach of several points takes the nearest, the
        earlier row on a tie. 0 is "no point here"."""
        ny, nx = self.shape[-2:]
        z, url, image = self._files[k]
        if k:                                               # the plane is on the grid of its own image
            self._check(k, _header(self._files[k]))
        name = f"{url}::{self._tables[k]}"
        points = _table(z.read(self._tables[k]), name)
        if len(points) > MAX_POINTS:
            raise ValueError(f"{name}: {len(points)} points exceed the {MAX_POINTS} that uint16 numbers")
        outside = [p for p in points if not (0 <= p[1] < nx and 0 <= p[2] < ny)]
        if outside:
            line, x, y = outside[0]
            raise ValueError(f"{name}: {len(outside)} of its {len(points)} points lie outside the {nx} x {ny} "
                             f"(width x height) image {_base(image)}, the first at line {line}: x={x:g} y={y:g}; "
                             "the table is not in this image's pixels, x first")
        r = self._radius
        out = np.zeros((ny, nx), np.uint16)
        best = np.full((ny, nx), r * r + 1, np.uint16)      # squared distance to the nearest point so far
        for number, (_, px, py) in enumerate(points, start=1):
            y, x = floor(py), floor(px)
            y0, y1, x0, x1 = max(y - r, 0), min(y + r + 1, ny), max(x - r, 0), min(x + r + 1, nx)
            d2 = self._d2[y0 - y + r:y1 - y + r, x0 - x + r:x1 - x + r]
            near = d2 < best[y0:y1, x0:x1]
            out[y0:y1, x0:x1][near] = number
            best[y0:y1, x0:x1][near] = d2[near]
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _offers(members: list[str], limit: int = 20) -> str:
    """What a zip holds, as file counts by folder and extension."""
    kinds = Counter(f"{n.rpartition('/')[0]}/*{'.' + _base(n).rpartition('.')[2] if '.' in _base(n) else ''}"
                    for n in members)
    shown = [f"{count} {kind!r}" for kind, count in sorted(kinds.items())[:limit]]
    return ", ".join(shown) + (f", ... ({len(kinds)} kinds)" if len(kinds) > limit else "")


def _some(names: list[str], limit: int = 5) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (", ..." if len(names) > limit else "")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, exclude, points, radius = p.get("glob"), p.get("exclude"), p.get("points"), p.get("radius")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'set/leaves/*[0-9].jpg', got {glob!r}")
    if points is not None and (not isinstance(points, str) or STEM not in points or points.startswith("/")):
        raise ValueError(f"params.points must be the name of an image's table in the image's folder, with {STEM} "
                         f"for the image's file name without its extension, such as '{STEM}Lcentroids.txt'; "
                         f"got {points!r}")
    if radius is not None and points is None:
        raise ValueError("params.radius applies to the point label only: set params.points, or drop it to read "
                         "the images")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int)
                               or not 0 <= radius <= MAX_RADIUS):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if exclude is not None and (not isinstance(exclude, str) or not exclude):
        raise ValueError(f"params.exclude must be a member name pattern such as '*/tzn5.jpg', got {exclude!r}")
    if not src.urls or len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls must name at least one zip, each once")

    files: list[File] = []
    listing: dict[str, set[str]] = {}               # zip url -> its member names
    for url in src.urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        names = sorted(n for n in members if fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip holds {_offers(members)}")
        if exclude is not None:
            names = [n for n in names if not fnmatchcase(n, exclude)]
            if not names:
                raise ValueError(f"params.exclude {exclude!r} leaves out every member of {url} that params.glob "
                                 f"{glob!r} matches")
        files += [(z, url, n) for n in names]
        listing[url] = set(members)

    frame = _header(files[0])                       # height, width, samples; nothing is decoded
    if points is None:
        return _Images(files, frame)

    tables = []
    for _, _, image in files:
        folder, _, base = image.rpartition("/")
        stem = base.rpartition(".")[0] or base
        tables.append((folder + "/" if folder else "") + points.replace(STEM, stem))
    missing = [k for k, t in enumerate(tables) if t not in listing[files[k][1]]]
    if missing:
        z, url, image = files[missing[0]]
        folder = image.rpartition("/")[0]
        images = {f[2] for f in files}
        beside = sorted(_base(n) for n in listing[url] if n.rpartition("/")[0] == folder and n not in images)
        raise ValueError(f"{len(missing)} of the {len(files)} images have no table named by params.points "
                         f"{points!r}: {_some([tables[k] for k in missing])}. The folder of the first, "
                         f"{_base(image)!r}, holds beside the array's images: {_some(beside, 12) or 'nothing'}. "
                         "Every image of a point label needs its table: correct params.points, or narrow "
                         "params.glob (in the raw as well) to the images that have one")
    return _Points(files, tables, frame, radius or 0)
