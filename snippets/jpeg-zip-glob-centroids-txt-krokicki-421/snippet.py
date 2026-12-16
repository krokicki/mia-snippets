"""The point annotations of JPEG images in a zip, one tab-separated text table per image, painted on the image
grid: one image per z plane, each point a disc filled with the point's number in its table.

Each url names one zip; `params.glob` picks the images inside it, sorted by member name, the planes and the order
`jpeg-zip-glob` gives the same urls and glob, so the label pairs with that raw. The table of `<folder>/<stem>.jpg`
is `<folder>/<stem>Lcentroids.txt` (`params.suffix` names another ending). A table is one point per line, x (the
column) then y (the row) in image pixels, in one of two variants:

- an ImageJ Results table: a header line naming the columns `X` and `Y`, before them a column without a name that
  numbers the rows from 1, and real-valued coordinates in which a pixel's centre is at +0.5;
- two columns of whole numbers, x then y, without a header line.

A point marks the pixel (floor(y), floor(x)).

`open_array` reads each zip's directory and the first image's frame header. `read` reads, for each plane it needs,
that image's frame header (its size must be the first image's) and its table. No image is decoded.
"""
from fnmatch import fnmatchcase
from math import floor, isfinite
from typing import BinaryIO
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SUFFIX = "Lcentroids.txt"   # the table of <stem>.jpg is <stem>Lcentroids.txt
MAX_RADIUS = 255            # keeps a squared distance inside uint16
MAX_POINTS = 65535          # ids are uint16
SHOWN = 12                  # names listed in an error
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

File = tuple[ZipFile, str, str, str]    # open zip, its url, image member, table member: one per z plane


def _marker(fh: BinaryIO) -> int | None:
    """The next marker's code, after its 0xFF and any fill bytes; None where the stream holds no marker."""
    b = fh.read(1)
    if b != b"\xff":
        return None
    while b == b"\xff":
        b = fh.read(1)
    return b[0] if b else None


def _jpeg_size(fh: BinaryIO, name: str) -> tuple[int, int]:
    """(rows, columns) from the start-of-frame segment, read segment by segment; nothing is decoded."""
    start = fh.read(2)
    if start != b"\xff\xd8":
        raise ValueError(f"{name} is not a JPEG (starts {start + fh.read(2)!r})")
    while (marker := _marker(fh)) is not None:
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:    # markers without a length
            continue
        if marker in (0xD9, 0xDA):                      # the end, or a scan before any frame header
            break
        length = fh.read(2)
        if len(length) < 2:
            break
        if marker in SOF:
            frame = fh.read(5)                          # precision, rows, columns
            if len(frame) < 5:
                break
            ny, nx = int.from_bytes(frame[1:3], "big"), int.from_bytes(frame[3:5], "big")
            if ny == 0 or nx == 0:
                raise ValueError(f"{name}: the JPEG frame header gives a size of {nx}x{ny}")
            return ny, nx
        skip = int.from_bytes(length, "big") - 2
        if skip < 0 or len(fh.read(skip)) != skip:
            break
    raise ValueError(f"{name}: no JPEG start-of-frame segment found")


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if isfinite(value) else None


def _points(data: bytes, name: str, ny: int, nx: int) -> list[tuple[int, int]]:
    """The pixel (y, x) of each point of one table, in file order."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{name} is not a text table ({e})") from None
    rows = [(n, [c.strip() for c in line.split("\t")]) for n, line in enumerate(text.splitlines(), start=1)
            if line.strip()]
    if not rows:
        return []
    line, first = rows[0]
    if all(_number(c) is not None for c in first):      # no header line: x, y
        if len(first) != 2:
            raise ValueError(f"{name} line {line}: a table without a header line has two tab-separated columns, x "
                             f"then y; this line has {len(first)}: {first}")
        xi, yi, numbered = 0, 1, False
    else:
        if first.count("X") != 1 or first.count("Y") != 1:
            raise ValueError(f"{name} line {line}: the header {first} does not name each of the columns 'X' and "
                             "'Y' once (tab-separated)")
        xi, yi, numbered = first.index("X"), first.index("Y"), first[0] == ""
        rows = rows[1:]
    if len(rows) > MAX_POINTS:
        raise ValueError(f"{name}: {len(rows)} points exceed uint16 ids ({MAX_POINTS})")
    out = []
    for number, (line, cells) in enumerate(rows, start=1):
        if len(cells) != len(first):
            raise ValueError(f"{name} line {line}: {len(cells)} columns {cells}, the first line has {len(first)}")
        x, y = _number(cells[xi]), _number(cells[yi])
        if x is None or y is None:
            raise ValueError(f"{name} line {line}: x {cells[xi]!r}, y {cells[yi]!r} are not two numbers")
        if numbered and _number(cells[0]) != number:
            raise ValueError(f"{name} line {line}: the row is numbered {cells[0]!r} in its first column and is "
                             f"row {number} of the table; ids are the rows' numbers, which must count from 1")
        px, py = floor(x), floor(y)
        if not (0 <= px < nx and 0 <= py < ny):
            raise ValueError(f"{name} line {line}: point x={cells[xi]} y={cells[yi]} is outside the image of "
                             f"{nx} columns x {ny} rows (x is read as the column, y as the row)")
        out.append((py, px))
    return out


class _Centroids:
    """One painted table per plane, axes [z]yx, uint16."""

    def __init__(self, files: list[File], ny: int, nx: int, radius: int):
        self._files = files
        self._last: tuple[int, np.ndarray] | None = None    # the last plane painted: its regions are read in turn
        d = np.arange(-radius, radius + 1, dtype=np.int32) ** 2
        self._radius, self._d2 = radius, (d[:, None] + d[None, :]).astype(np.uint16)
        many = len(files) > 1
        self.axes = "zyx" if many else "yx"
        self.shape = ((len(files),) if many else ()) + (ny, nx)
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # neither the JPEG nor the table states a pixel size
        self.access = "plane"           # one table per plane: any y/x region costs that plane's table

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._cached(0)[inner]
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
        """Plane k: every point's disc (squared distance <= radius**2) filled with the point's number in its
        table. A pixel inside several discs takes the nearest point's number; the earlier row wins a tie. 0 is
        background."""
        z, url, image, table = self._files[k]
        ny, nx = self.shape[-2:]
        if k > 0:                       # image 0 gave the grid
            with z.open(image) as fh:
                size = _jpeg_size(fh, f"{url}::{image}")
            if size != (ny, nx):
                raise ValueError(f"{url}::{image} has {size[1]} columns x {size[0]} rows, the first image "
                                 f"({self._files[0][2]}) {nx} x {ny}; all images of one array must have one size: "
                                 "narrow params.glob to the images of one size")
        points = _points(z.read(table), f"{url}::{table}", ny, nx)     # zipfile inflates it and checks its CRC
        r = self._radius
        out = np.zeros((ny, nx), np.uint16)
        best = np.full((ny, nx), r * r + 1, np.uint16)      # squared distance to the nearest point so far
        for number, (y, x) in enumerate(points, start=1):
            y0, y1, x0, x1 = max(y - r, 0), min(y + r + 1, ny), max(x - r, 0), min(x + r + 1, nx)
            d2 = self._d2[y0 - y + r:y1 - y + r, x0 - x + r:x1 - x + r]
            near = d2 < best[y0:y1, x0:x1]
            out[y0:y1, x0:x1][near] = number
            best[y0:y1, x0:x1][near] = d2[near]
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folder(member: str) -> str:
    return member.rpartition("/")[0]


def _offers(members: list[str]) -> str:
    """What a zip holds, as `<folder>/*<extension>` (count) for an error that lists the choices."""
    counts: dict[str, int] = {}
    for m in members:
        folder, _, base = m.rpartition("/")
        key = f"{folder}/*.{base.rpartition('.')[2]}" if "." in base else f"{folder}/<no extension>"
        counts[key] = counts.get(key, 0) + 1
    shown = [f"{k!r} ({n})" for k, n in sorted(counts.items())]
    return ", ".join(shown[:3 * SHOWN]) + (f", ... ({len(shown)} in all)" if len(shown) > 3 * SHOWN else "")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, radius, suffix = p.get("glob"), p.get("radius", 0), p.get("suffix", SUFFIX)
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/natural/*[0-9].jpg', got {glob!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if not isinstance(suffix, str) or not suffix or "/" in suffix:
        raise ValueError(f"params.suffix must be the ending of a table's file name after its image's stem, such as "
                         f"{SUFFIX!r}, got {suffix!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls or len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) must name at least one zip, each once")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        members = [n for n in z.namelist() if not n.endswith("/")]
        if glob is None:
            raise ValueError("params.glob is needed: the member name pattern of the annotated images, the one the "
                             f"raw this label pairs with takes, such as 'set/natural/*[0-9].jpg'; {url} holds "
                             f"{_offers(members)}")
        images = sorted(n for n in members if fnmatchcase(n, glob))
        if not images:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip holds {_offers(members)}")
        tables = [n[:n.rindex(".")] + suffix if "." in n.rpartition("/")[2] else n + suffix for n in images]
        have = set(members)
        missing = [(n, t) for n, t in zip(images, tables) if t not in have]
        if missing:
            folders = {_folder(n) for n, _ in missing}
            near = sorted(n for n in members if _folder(n) in folders and n.endswith(suffix))
            lacking = [n + " (no " + t.rpartition("/")[2] + ")" for n, t in missing[:SHOWN]]
            raise ValueError(
                f"{len(missing)} of the {len(images)} images that params.glob {glob!r} matches in {url} have no "
                f"table <image stem>{suffix} beside them: {lacking}"
                f"{' ...' if len(missing) > SHOWN else ''}. The members of their folders that end in {suffix!r}: "
                f"{near[:SHOWN]}{' ...' if len(near) > SHOWN else ''}. An image without a table is not a plane of "
                "this label (a marker image '<stem>L.jpg' beside '<stem>.jpg' and '<stem>Lcentroids.txt' has none): "
                "narrow params.glob to the annotated images, e.g. '*[0-9x].jpg', in the label and in the raw it "
                "pairs with, or name the tables' ending in params.suffix")
        files += [(z, url, n, t) for n, t in zip(images, tables)]
    with files[0][0].open(files[0][2]) as fh:
        ny, nx = _jpeg_size(fh, f"{files[0][1]}::{files[0][2]}")
    return _Centroids(files, ny, nx, radius)
