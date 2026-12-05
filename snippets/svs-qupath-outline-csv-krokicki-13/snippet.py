"""The hand-drawn regions of one QuPath vertex CSV ('X_base, Y_base', one header line per annotation), filled on
the full-resolution pixel grid of the Aperio SVS slide they were drawn on, as a yx uint8 {0, 1} mask.

Two urls: the CSV (a zip member or a plain url) and its slide. Of the slide only the first page's header is
read, for the grid's size; a slide is up to 200k pixels on a side, so the mask is never built whole: a read
fills only the pixels of the region it is asked for. A block of the CSV is one annotation and may hold several
rings one after another (the parts and the holes of a region), which are filled together. See README.md."""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

HEADER = ["X_base", "Y_base"]       # the line that starts every block of vertices, exactly as the files write it
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
MPP = re.compile(r"\|\s*MPP\s*=\s*([0-9.eE+-]+)")      # Aperio ImageDescription: "...|AppMag = 20|MPP = 0.5030|..."
BAND = 1 << 22                      # an outline is filled over at most about this many pixels at a time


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


def _blocks(text: str, name: str) -> list[np.ndarray]:
    """The file's blocks in file order, each an (n, 2) float64 array of x, y: a block is a header line and the
    vertex rows up to the next header line. Anything else in the file is refused."""
    blocks: list[list[tuple[float, float]]] = []
    for number, line in enumerate(text.splitlines(), 1):
        fields = [f.strip() for f in line.split(",")]
        if fields == HEADER:
            blocks.append([])
            continue
        if not blocks:
            raise ValueError(f"{name} line {number}: the file starts with {line[:60]!r}, not with the header "
                             f"line {', '.join(HEADER)!r}")
        try:
            x, y = (float(f) for f in fields)
        except ValueError:      # not two fields, or a field that is not a number
            x = y = math.nan
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError(f"{name} line {number}: {line[:60]!r} is neither the header line nor two finite "
                             "numbers x, y")
        blocks[-1].append((x, y))
    for i, b in enumerate(blocks):
        if len(b) < 3:
            raise ValueError(f"{name}: block {i + 1} of {len(blocks)} has {len(b)} vertices, which enclose nothing")
    return [np.array(b, np.float64) for b in blocks]


def _is_tile(block: np.ndarray) -> bool:
    """A block that QuPath's tiling wrote, not a hand: exactly the four corners of an axis-aligned square, every
    coordinate a whole number."""
    if len(block) != 4 or not np.array_equal(block, np.round(block)):
        return False
    xs, ys = np.unique(block[:, 0]), np.unique(block[:, 1])
    return len(xs) == 2 and len(ys) == 2 and len(np.unique(block, axis=0)) == 4 and xs[1] - xs[0] == ys[1] - ys[0]


def _rings(block: np.ndarray) -> list[np.ndarray]:
    """The rings a block holds one after another. A ring ends where its first vertex comes again, which is how
    QuPath writes the rings of a region (its parts and their holes, each closed on its first vertex); the
    repeated vertex is dropped. Vertices after the last such vertex, or a block without one, are a ring that was
    left open: it is closed by the edge from its last vertex to its first."""
    points = [tuple(p) for p in block.tolist()]
    rings, start = [], 0
    for i, p in enumerate(points):
        if i > start + 1 and p == points[start]:
            rings.append(block[start:i])
            start = i + 1
    if start < len(points):
        rings.append(block[start:])
    return rings


class _Outline:
    """One block of vertices as a region in level-0 pixel coordinates: the edges of its closed rings."""

    def __init__(self, block: np.ndarray):
        rings = _rings(block)
        a, b = np.concatenate(rings), np.concatenate([np.roll(r, -1, axis=0) for r in rings])
        self.y0, self.x0 = (int(np.floor(v)) for v in (a[:, 1].min(), a[:, 0].min()))     # pixels it can touch:
        self.y1, self.x1 = (int(np.ceil(v)) for v in (a[:, 1].max(), a[:, 0].max()))      # [y0, y1) x [x0, x1)
        # every edge from its upper to its lower end, so that an edge drawn twice (there and back) crosses each
        # row at exactly the same x and cancels; a horizontal edge crosses no row of pixel centres
        down = a[:, 1] < b[:, 1]
        up = a[:, 1] > b[:, 1]
        top, bottom = np.concatenate([a[down], b[up]]), np.concatenate([b[down], a[up]])
        self._xa, self._ya, self._xb, self._yb = top[:, 0], top[:, 1], bottom[:, 0], bottom[:, 1]

    def fill(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Bool (y1 - y0, x1 - x0): the pixels of rows [y0, y1) and columns [x0, x1) whose centre (x + 0.5,
        y + 0.5) lies inside, by the even-odd rule over all rings: an odd number of edges crosses the row to its
        right. So a ring inside another ring of the same block is a hole, and a ring inside that is filled."""
        xa, ya, xb, yb = self._xa, self._ya, self._xb, self._yb
        r0 = np.clip(np.ceil(ya - 0.5), y0, y1).astype(np.int64)        # an edge crosses the rows r0 <= r < r1
        r1 = np.clip(np.ceil(yb - 0.5), y0, y1).astype(np.int64)        # of the window
        n = r1 - r0
        e = np.repeat(np.arange(n.size), n)                             # one entry per crossing
        rows = r0[e] + np.arange(e.size) - np.repeat(np.cumsum(n) - n, n)
        at = xa[e] + (xb[e] - xa[e]) * (rows + 0.5 - ya[e]) / (yb[e] - ya[e])       # x where it crosses the row
        k = np.clip(np.ceil(at - 0.5), x0, x1).astype(np.int64) - x0   # columns [0, k) are left of it
        w = x1 - x0
        hits = np.bincount((rows - y0) * (w + 1) + k, minlength=(y1 - y0) * (w + 1)).reshape(y1 - y0, w + 1)
        right = hits[:, ::-1].cumsum(axis=1)[:, ::-1]                   # right[:, j]: crossings with k >= j
        return right[:, 1:] % 2 == 1


class _Mask:
    """The union of the filled blocks on the slide's level-0 grid: 1 where a pixel's centre lies inside at
    least one block's region, 0 elsewhere."""

    axes = "yx"
    dtype = np.dtype("uint8")
    access = "chunk"            # a read costs what its region costs; the CSV was read whole at open

    def __init__(self, outlines: list[_Outline], shape: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        self._outlines, self.shape, self.voxel_size_nm = outlines, shape, voxel_size_nm

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        rows = y0 + np.unique(yi)                       # the rows asked for, ascending: only these are filled
        out = np.zeros((rows.size, x1 - x0), self.dtype)
        starts = np.flatnonzero(np.diff(rows, prepend=-2) != 1)         # each run of consecutive rows is one box
        for at, end in zip(starts, [*starts[1:], rows.size]):
            top, bottom = int(rows[at]), int(rows[end - 1]) + 1
            for p in self._outlines:
                a0, a1, b0, b1 = max(top, p.y0), min(bottom, p.y1), max(x0, p.x0), min(x1, p.x1)
                if a0 >= a1 or b0 >= b1:
                    continue
                step = max(1, BAND // (b1 - b0))
                for r in range(a0, a1, step):
                    s = min(r + step, a1)
                    out[at + r - top:at + s - top, b0 - x0:b1 - x0][p.fill(r, s, b0, b1)] = 1
        return np.array(out[np.searchsorted(rows, y0 + yi)][..., xi])


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, a server that states no size or ignores Range: staged whole
        return open(io.fetch(url), "rb")


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """(rows, columns) of the slide's full-resolution level and its pixel size, from the first page's header."""
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]         # only this IFD is parsed; no pixel is read
        if not isinstance(page, tifffile.TiffPage) or not (page.description or "").startswith("Aperio"):
            raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not start "
                             "with 'Aperio'), so its first page is not known to be the full-resolution level")
        if page.imagedepth != 1 or page.imagelength < 1 or page.imagewidth < 1:
            raise ValueError(f"{url}: the first page is {page.shape}, not one 2D plane")
        mpp = MPP.search(page.description)
        try:
            nm = float(mpp.group(1)) * 1000 if mpp else 0.0
        except ValueError:
            nm = 0.0
        return (int(page.imagelength), int(page.imagewidth)), ({"y": nm, "x": nm} if nm > 0 else None)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError(f"urls must name two files, an outline CSV and the SVS slide it was drawn on; got "
                         f"{len(src.urls)}")
    slides, tables = [], []
    for url in src.urls:            # told apart by their first bytes, not by their names or their order
        fh = _open(io, url)
        (slides if fh.read(4) in TIFF_MAGIC else tables).append((url, fh))
        fh.seek(0)
    if len(slides) != 1:
        for _, fh in slides + tables:
            fh.close()
        raise ValueError(f"urls must name one TIFF (the SVS slide) and one outline CSV; {len(slides)} of the two "
                         "start as a TIFF")
    (slide_url, slide), (table_url, table) = slides[0], tables[0]
    with table:
        data = table.read()
    shape, voxel_size_nm = _grid(slide, slide_url)
    name = table_url.rsplit("/", 1)[-1]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{table_url}: not UTF-8 text, so not an outline CSV") from None
    blocks = _blocks(text, name)
    if not blocks:
        raise ValueError(f"{table_url}: the file is empty ({len(data)} bytes): it holds no outline, and that is "
                         "not a statement that the slide has no tumour")
    drawn = [b for b in blocks if not _is_tile(b)]
    if not drawn:
        raise ValueError(f"{table_url}: all {len(blocks)} blocks are whole-number squares, which this snippet "
                         "takes for QuPath tiles and leaves out; without a hand-drawn outline there is no mask")
    return _Mask([_Outline(b) for b in drawn], shape, voxel_size_nm)
