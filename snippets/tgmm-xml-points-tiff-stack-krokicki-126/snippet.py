"""A label only: the nuclei of one TGMM tracking document (`GMEMfinalResult_frame####.xml`, one per timepoint: a
`<document>` of `<GaussianMixtureModel .../>` elements, one per tracked nucleus) marked on the grid of the multi-page
TIFF stack of the same timepoint, as `zyx` instance ids.

`urls` are the document and the stack, in either order, told apart by their first bytes. Of the stack only the
header is read (its pages and their rows and columns, as tiff-zip-member-krokicki-17 shapes it for the raw), never a
pixel; `open_array` reads that and the whole document, and checks every element.

An element marks one voxel, every other voxel is 0. Its centroid is the attribute `m`, three numbers in voxels:

    row     y = the first number of m, from the first stored row of a page
    column  x = the second number of m
    plane   z = the third number of m, the 0-based page of the stack

each rounded to the nearest whole number (a voxel's centre is at its index). TGMM calls the three `x y z`, but its x
runs down the rows of a TIFF page and its y along the columns: measured on the pixels of two stacks, see the README.
The voxel holds the element's 1-based position in the document. The attributes `id`, `lineage` and `parent` are not
painted: the ids have gaps and nothing keeps one off 0, the background. With `radius`, every voxel within that many
voxels of an element's voxel is marked too (a ball). `read` paints only the region it is asked for; nothing is kept
between reads.
"""
import math
import re
import xml.etree.ElementTree as ElementTree
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
ROOT, NUCLEUS = "document", "GaussianMixtureModel"
AXIS = {"Z": "z", "Q": "z", "I": "z", "Y": "y", "X": "x"}   # tifffile letter -> zyx, as tiff-zip-member-krokicki-17
XML_MAX = 256 << 20                     # a nucleus is about 450 bytes; more than this is not one frame's document
SHOWN = 20                              # entries listed in an error at most
NUMBER = re.compile(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?")
FRAME = re.compile(r"frame([0-9]+)\.xml$", re.IGNORECASE)   # GMEMfinalResult_frame0012.xml
TIME = re.compile(r"_t([0-9]+)(?=[_.])")                    # ..._p00_c00_t0012_reg_preview.ome.tif
READS = ("this snippet reads one TGMM tracking document (<document> holding one <GaussianMixtureModel m=\"x y z\" "
         "dims=\"3\" scale=\"1 1 1\" .../> per nucleus, as GMEMfinalResult_frame####.xml) and the multi-page TIFF "
         "stack of the same timepoint")
Index = int | slice
Nucleus = tuple[int, str, float, float, float]      # element number from 1, its id attribute, m's three numbers


def _file(io: IO, url: str) -> BinaryIO:
    """The file, seekable: by range, or staged whole when ranges will not do."""
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range
        return open(io.fetch(url), "rb")


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    with _file(io, url) as f:
        return f.read(n)


def _name(url: str) -> str:
    return url.rsplit("/", 1)[-1]


def _grid(io: IO, url: str) -> tuple[int, int, int]:
    """(planes, rows, columns) of a TIFF stack, from its header: tifffile's first series without its axes of
    length 1, which must be a z axis (Z, or the I and Q of pages that say nothing more), Y and X."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        if "".join(AXIS.get(a, "?") for a, _ in kept) != "zyx":
            raise ValueError(f"{url}: tifffile axes {series.axes!r} {tuple(series.shape)} in {len(tif.pages)} pages; "
                             "the stack must be planes of one grey channel, one page per z plane (zyx, as "
                             "tiff-zip-member-krokicki-17 reads it for the raw): the centroids are 3D")
        return kept[0][1], kept[1][1], kept[2][1]


def _numbers(text: str | None, count: int) -> list[float] | None:
    """`count` numbers separated by blanks, or None when the text is anything else."""
    fields = (text or "").split()
    if len(fields) != count or not all(NUMBER.fullmatch(field) for field in fields):
        return None
    return [float(field) for field in fields]


def _nuclei(data: bytes, url: str) -> list[Nucleus]:
    """The nuclei of one document, in document order, each checked: three dimensions, a scale of 1 1 1 and a centroid
    of three numbers."""
    if len(data) > XML_MAX:
        raise ValueError(f"{url}: more than {XML_MAX} bytes, not one frame's TGMM document")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: the document declares a DOCTYPE or an entity, which a TGMM document does not; it "
                         "is not parsed")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: does not parse as XML ({e}): starts {data[:40]!r}; {READS}") from None
    tags: dict[str, int] = {}
    for child in root:
        tags[child.tag] = tags.get(child.tag, 0) + 1
    if root.tag != ROOT or set(tags) - {NUCLEUS}:
        found = ", ".join(f"<{tag}> ({n})" for tag, n in sorted(tags.items())[:SHOWN]) or "no elements"
        raise ValueError(f"{url}: the root element is <{root.tag}> and holds {found}; {READS}")
    if not tags:
        raise ValueError(f"{url}: the document holds no <{NUCLEUS}> element: a frame in which no nucleus is tracked "
                         "(the tracks of a sample can end before its stacks do). There is nothing to mark; bind a "
                         "frame that has nuclei")
    nuclei: list[Nucleus] = []
    for number, e in enumerate(root, 1):
        ident = e.get("id", "?")
        what = f"{url}: element {number} of {len(root)} (id {ident[:40]!r})"
        m = _numbers(e.get("m"), 3)
        if e.get("dims", "3").strip() != "3" or m is None:
            raise ValueError(f"{what} has dims {e.get('dims')!r} and m {str(e.get('m'))[:80]!r}; a nucleus has "
                             f"dims=\"3\" and a centroid m of three numbers; {READS}")
        if e.get("scale") is not None and _numbers(e.get("scale"), 3) != [1.0, 1.0, 1.0]:
            raise ValueError(f"{what} has scale {str(e.get('scale'))[:80]!r}; this snippet reads documents whose "
                             "scale is 1 1 1, where m is in voxels of the stack. With another scale it is not "
                             "known whether m counts voxels or scaled units, and no file with one was seen")
        nuclei.append((number, ident, m[0], m[1], m[2]))
    return nuclei


def _check_pair(table: str, stack: str) -> None:
    """A document named ...frame<n>.xml and a stack with one _t<n>_ field in its name are of the same timepoint: a
    document is numbered by the timepoint of the stack it tracked (measured on idr0051). Other names are not
    judged."""
    frame, times = FRAME.search(_name(table)), TIME.findall(_name(stack))
    if frame and len(times) == 1 and int(frame.group(1)) != int(times[0]):
        raise ValueError(f"the document {_name(table)} is frame {int(frame.group(1))} and the stack {_name(stack)} "
                         f"is timepoint {int(times[0])}: a frame's nuclei are marked on the stack of its own "
                         f"timepoint. Bind frame{frame.group(1)} with the stack whose name holds "
                         f"_t{frame.group(1)}")


class _Points:
    """zyx instance ids: each nucleus's id at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the document is read at open): the harness may search it whole
    voxel_size_nm: dict[str, float] | None = None   # the document states none (its scale is a ratio, not a size)

    def __init__(self, shape: tuple[int, int, int], z: np.ndarray, y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self._z, self._y, self._x, self._radius = z, y, x, radius       # element k + 1 of the document is point k
        self.n_points = len(z)
        self.dtype: np.dtype = np.dtype("uint16" if self.n_points <= 65535 else "uint32")

    def _paint(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Paint plane k into `out`, which is zeros and stands at row y0 and column x0 of the plane. A voxel in reach
        of several points takes the nearest, measured between voxels, and the lower id of two equally near (two
        nuclei at one voxel: the first): each voxel is decided alone, so a region reads as the same voxels of the
        array."""
        r = self._radius
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return
        # the part of `out` that these points reach: the distances are kept for that part only, not for a whole plane
        top, left = max(int(self._y[near].min()) - r, y0), max(int(self._x[near].min()) - r, x0)
        bottom, right = min(int(self._y[near].max()) + r + 1, y1), min(int(self._x[near].max()) + r + 1, x1)
        if top >= bottom or left >= right:
            return
        part = out[top - y0:bottom - y0, left - x0:right - x0]
        best = np.full(part.shape, np.iinfo(np.int64).max, np.int64)    # squared distance to the voxel's point
        for i in near.tolist():                                          # ids ascend: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, top), min(yc + reach + 1, bottom)
            xa, xb = max(xc - reach, left), min(xc + reach + 1, right)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - top, yb - top), slice(xa - left, xb - left)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            part[ys, xs][take] = i + 1

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                self._paint(out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                self._paint(box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    tables: list[str] = []
    stacks: list[str] = []
    starts: list[str] = []
    for url in src.urls:
        for file in io.expand(url):             # a glob url as its files; any other url as itself
            head = _head(io, file, 4)
            starts.append(f"{file} starts {head!r}")
            (stacks if head in TIFF else tables).append(file)
    if len(tables) != 1 or len(stacks) != 1:
        raise ValueError(f"the urls are {len(stacks)} TIFF file(s) and {len(tables)} other file(s); {READS}: bind "
                         "exactly the two, one label per timepoint. " + "; ".join(starts[:SHOWN]))
    table, stack = tables[0], stacks[0]
    _check_pair(table, stack)

    nuclei = _nuclei(_head(io, table, XML_MAX + 1), table)
    nz, ny, nx = _grid(io, stack)
    # TGMM's x is the row of a TIFF page and its y the column; a voxel's centre is at its index
    y = np.array([math.floor(n[2] + 0.5) for n in nuclei], np.int64)
    x = np.array([math.floor(n[3] + 0.5) for n in nuclei], np.int64)
    z = np.array([math.floor(n[4] + 0.5) for n in nuclei], np.int64)
    outside = np.flatnonzero(~((z >= 0) & (z < nz) & (y >= 0) & (y < ny) & (x >= 0) & (x < nx)))
    if outside.size:
        number, ident, m0, m1, m2 = nuclei[int(outside[0])]
        raise ValueError(f"{outside.size} of the document's {len(nuclei)} nuclei lie outside the stack's {nz} planes "
                         f"of {ny} rows and {nx} columns ({_name(stack)}), the first element {number} (id "
                         f"{ident[:40]!r}) with m {m0:g} {m1:g} {m2:g}. The first number of m is a row from 0 to "
                         f"{ny - 1}, the second a column from 0 to {nx - 1} and the third a plane from 0 to "
                         f"{nz - 1}, each rounded to the nearest; the document ({_name(table)}) is not of this "
                         "stack. Bind the stack the nuclei were tracked on: the registered stack of the document's "
                         "own sample and timepoint")
    return _Points((nz, ny, nx), z, y, x, radius)
