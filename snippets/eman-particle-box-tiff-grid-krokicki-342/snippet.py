"""The particles of one plain EMAN `.box` file (headerless text, one row `x y width height` per particle: the
corner and size of the box picked around it) as a label on the grid of the TIFF micrograph they were boxed on:
yx uint16, 0 for background and the particle's 1-based number in the file at its box centre (one pixel, or a disc
of `radius` pixels) or over its whole box.

Two urls: the .box, then the micrograph, of which only the first page's header is read, for the grid. The file
does not say whether its y counts rows down from the first stored row or up from the last one, so the binding has
to: `y_axis`. `open_array` reads the header and the .box (a few kB of text, no pixels) and checks every row; a
read paints only the marks its region touches.
"""
import math
import re
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

Y_AXES = ("up", "down")
MARKS = ("centre", "box")
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
NUMBER = re.compile(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")      # no nan, inf or 1_000, which float() takes
TABLE_MAX = 16 << 20            # a .box file is kB; more than this is not one
RADIUS_MAX = 2048
SHOWN = 8                       # rows an error lists before it says how many more there are
T = TypeVar("T")


def _read(io: IO, url: str, use: Callable[[BinaryIO], T]) -> T:
    """`use(file)` on the url read by range, or, where ranges will not do (a server that ignores Range), on the
    whole file staged."""
    try:
        with io.open(url) as fh:
            return use(fh)
    except NeedsFetch:
        with open(io.fetch(url), "rb") as fh:
            return use(fh)


def _grid(url: str, fh: BinaryIO) -> tuple[int, int]:
    """(rows, columns) of the TIFF's first page."""
    magic = fh.read(4)
    fh.seek(0)
    if magic not in TIFF_MAGIC:
        raise ValueError(f"{url} starts with {magic!r}: the second url must be the TIFF micrograph the boxes are on; "
                         "the .box file is the first url")
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]             # only this IFD is parsed, and no pixel of it
        if not isinstance(page, tifffile.TiffPage):
            raise ValueError(f"{url}: the first IFD is not an image page")
        return int(page.imagelength), int(page.imagewidth)


def _boxes(data: bytes, url: str) -> list[tuple[float, float, float, float]]:
    """(x, y, width, height) of every row, in file order; blank lines are skipped. [] for a file without rows."""
    if data[:4] in TIFF_MAGIC:
        raise ValueError(f"{url} is a TIFF: the first url must be the .box file, the second the micrograph")
    if len(data) > TABLE_MAX:
        raise ValueError(f"{url}: more than {TABLE_MAX} bytes, not a .box file")
    try:
        text = data.decode("utf-8-sig")
        if "\x00" in text:
            raise UnicodeError("NUL bytes: a binary file")
    except UnicodeError:
        raise ValueError(f"{url}: not a text file (it starts with {data[:8]!r}); the first url must be the .box "
                         "file") from None
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        cells = line.split()
        if not cells:
            continue
        if len(cells) != 4 or not all(NUMBER.fullmatch(c) for c in cells):
            what = f"{len(cells)} columns {[c[:20] for c in cells[:8]]}"
            if len(cells) == 5 and cells[4] in ("-1", "-2"):
                what += " (a fifth column of -1 / -2 flags the two ends of a helix: this is an EMAN helix .box)"
            raise ValueError(f"{url}: line {n} is not the four numbers `x y width height` of a particle box, "
                             f"separated by tabs or spaces: found {what}. A plain EMAN .box file has no header "
                             "line and no other columns")
        x, y, w, h = (float(c) for c in cells)
        if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
            raise ValueError(f"{url}: line {n} is not a box: x {x:g} y {y:g} width {w:g} height {h:g}")
        out.append((x, y, w, h))
    return out


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return k, k + 1, 0


class _Particles:
    """Marks on a (ny, nx) grid, yx: particle k (from 1) holds the pixels of its mark, a pixel inside several marks
    going to the particle whose centre pixel is nearest (the lowest number on a tie); 0 where there is none."""

    axes: str = "yx"
    access: str = "file"        # the .box is read at open; reads cost no bytes, so a whole plane is cheap
    dtype: np.dtype = np.dtype("uint16")
    voxel_size_nm: dict[str, float] | None = None       # a .box file states none

    def __init__(self, shape: tuple[int, int], marks: np.ndarray, radius: int | None) -> None:
        self.shape: tuple[int, ...] = shape
        self._marks = marks             # rows of r0, c0, r1, c1, rc, cc: the mark lies in [r0, r1) x [c0, c1), all
        self._radius = radius           # on the grid; (rc, cc) is the centre pixel. A radius makes the mark a disc

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        nearest = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the id's centre
        m = self._marks
        for k in np.flatnonzero((m[:, 0] < y1) & (m[:, 2] > y0) & (m[:, 1] < x1) & (m[:, 3] > x0)):
            r0, c0, r1, c1, rc, cc = (int(v) for v in m[k])
            r0, r1, c0, c1 = max(r0, y0), min(r1, y1), max(c0, x0), min(c1, x1)
            yy, xx = np.ogrid[r0:r1, c0:c1]
            d = (yy - rc) ** 2 + (xx - cc) ** 2
            at = slice(r0 - y0, r1 - y0), slice(c0 - x0, c1 - x0)
            take = d < nearest[at]                      # in file order, so the lower number keeps a tie
            if self._radius is not None:
                take &= d <= self._radius ** 2
            nearest[at][take] = d[take]
            out[at][take] = k + 1
        return np.array(out[yi][..., xi])


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    y_axis, mark, radius, clip = p.get("y_axis"), p.get("mark"), p.get("radius"), p.get("clip", False)
    if y_axis not in Y_AXES:
        raise ValueError(f"params.y_axis must be one of {Y_AXES}, got {y_axis!r}: 'down' when the file's y counts "
                         "rows from the first stored row of the TIFF, 'up' when it counts them from the last")
    if mark not in MARKS:
        raise ValueError(f"params.mark must be one of {MARKS}, got {mark!r}: 'centre' marks each particle at the "
                         "centre of its box, 'box' fills the box")
    if radius is not None and mark != "centre":
        raise ValueError("params.radius applies to mark: centre only")
    radius = 0 if radius is None else radius
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of pixels, 0..{RADIUS_MAX}, got {radius!r}")
    if not isinstance(clip, bool):
        raise ValueError(f"params.clip must be true or false, got {clip!r}")
    if len(src.urls) != 2:
        raise ValueError("eman-particle-box-tiff-grid-krokicki-342 reads two urls, the .box file and then the "
                         f"TIFF micrograph its boxes are on, got {len(src.urls)}")
    box_url, tiff_url = src.urls
    ny, nx = _read(io, tiff_url, lambda fh: _grid(tiff_url, fh))
    boxes = _boxes(_read(io, box_url, lambda fh: fh.read(TABLE_MAX + 1)), box_url)
    if len(boxes) > 65535:
        raise ValueError(f"{box_url}: {len(boxes)} particles exceed uint16 ids")

    def fits(n: int) -> str:
        xs, ys = [b[0] for b in boxes], [b[1] for b in boxes]
        return (f"The file's {len(boxes)} boxes span x {min(xs):g}..{max(b[0] + b[2] for b in boxes):g} and y "
                f"{min(ys):g}..{max(b[1] + b[3] for b in boxes):g}; the first page of {tiff_url} is {nx} wide (x) "
                f"and {ny} high (y). {n} of {len(boxes)} boxes are concerned")

    def shown(rows: list[str]) -> str:
        return "; ".join(rows[:SHOWN]) + (f"; and {len(rows) - SHOWN} more" if len(rows) > SHOWN else "")

    marks = np.zeros((len(boxes), 6), np.int64)
    outside, lost, seen = [], [], {}
    for k, (x, y, w, h) in enumerate(boxes):
        # x is the column and y the row count of the box's corner, a box covering every pixel it touches; the centre
        # x + width / 2, y + height / 2 lies in pixel floor(..). With y up the rows are counted from the last stored
        # row: row = ny - 1 - y
        c0, c1, j0, j1 = math.floor(x), math.ceil(x + w), math.floor(y), math.ceil(y + h)
        cc, jc = math.floor(x + w / 2), math.floor(y + h / 2)
        row = f"box {k + 1} (x {x:g} y {y:g} width {w:g} height {h:g})"
        if not (0 <= cc < nx and 0 <= jc < ny):
            lost.append(row)
        elif c0 < 0 or j0 < 0 or c1 > nx or j1 > ny:
            outside.append(row)
        c0, c1, j0, j1 = max(c0, 0), min(c1, nx), max(j0, 0), min(j1, ny)
        r0, r1, rc = (ny - j1, ny - j0, ny - 1 - jc) if y_axis == "up" else (j0, j1, jc)
        if (rc, cc) in seen:
            raise ValueError(f"{box_url}: boxes {seen[rc, cc]} and {k + 1} have the same centre pixel (x {cc}, y "
                             f"{jc}); one of the two particles would be lost")
        seen[rc, cc] = k + 1
        if mark == "centre":        # the square around the disc, on the grid
            r0, r1 = max(rc - radius, 0), min(rc + radius + 1, ny)
            c0, c1 = max(cc - radius, 0), min(cc + radius + 1, nx)
        marks[k] = r0, c0, r1, c1, rc, cc
    if lost:
        raise ValueError(f"{box_url}: the centre of a box is outside the micrograph: {shown(lost)}. "
                         f"{fits(len(lost))}. Is the second url the micrograph this file was boxed on?")
    if outside and not clip:
        raise ValueError(f"{box_url}: a box reaches past the edge of the micrograph: {shown(outside)}. "
                         f"{fits(len(outside))}. Either the second url is not the micrograph this file was boxed "
                         "on, or these were boxed at its edge: params.clip: true keeps them, cut at the edge "
                         "(their centres are on the micrograph)")
    return _Particles((ny, nx), marks, radius if mark == "centre" else None)
