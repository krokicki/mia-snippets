"""The polygons of a HALO `.annotations` XML file, filled as yx uint8 semantic ids on the full-resolution pixel
grid of the Aperio SVS slide they were drawn on.

Two urls: the SVS (only its first TIFF page's tags are read, for the shape and the pixel size; never a pixel)
and the annotation file. A pixel holds the 1-based position, in `params.layers`, of the layer whose regions
enclose its centre, 0 where none does. A slide is about 50,000 pixels on a side, so a read fills only the region
it is asked for."""
import re
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BAND = 1 << 22      # a read is filled over at most about this many pixels at a time
MPP = re.compile(r"\|\s*MPP\s*=\s*([0-9.eE+-]+)")      # Aperio ImageDescription: "...|AppMag = 20|MPP = 0.5016|..."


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


class _Region:
    """One polygon region: the edges of its closed outline, in level-0 pixel coordinates (x right, y down, an
    integer coordinate being a pixel corner), and whether it is a negative region (NegativeROA="1")."""

    def __init__(self, xy: np.ndarray, negative: bool):
        self.negative = negative
        xa, ya = xy[:, 0], xy[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)           # the last vertex is joined to the first
        self.y0, self.x0 = int(np.floor(ya.min())), int(np.floor(xa.min()))     # the pixels it can hold:
        self.y1, self.x1 = int(np.ceil(ya.max())), int(np.ceil(xa.max()))       # [y0, y1) x [x0, x1)
        sloped = ya != yb                                   # a horizontal edge crosses no row of pixel centres
        self._xa, self._ya, self._xb, self._yb = xa[sloped], ya[sloped], xb[sloped], yb[sloped]
        self._turn = np.where(self._yb > self._ya, 1.0, -1.0)
        # an edge crosses the rows of pixel centres r0 <= r < r1
        self._r0 = np.ceil(np.minimum(self._ya, self._yb) - 0.5)
        self._r1 = np.ceil(np.maximum(self._ya, self._yb) - 0.5)

    def holds(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Bool (y1 - y0, x1 - x0): the pixels of rows [y0, y1) and columns [x0, x1) whose centre (x + 0.5,
        y + 0.5) the outline winds around, in either direction and any number of times (winding number != 0)."""
        h, w = y1 - y0, x1 - x0
        use = (self._r0 < y1) & (self._r1 > y0)
        r0 = np.maximum(self._r0[use], y0).astype(np.int64)
        n = np.minimum(self._r1[use], y1).astype(np.int64) - r0     # rows of the window each edge crosses (>= 1)
        edge = np.repeat(np.arange(n.size), n)                      # one entry per crossing of a row
        row = r0[edge] + np.arange(edge.size) - np.repeat(np.cumsum(n) - n, n)
        xa, ya, xb, yb = (v[use][edge] for v in (self._xa, self._ya, self._xb, self._yb))
        cross = xa + (xb - xa) * (row + 0.5 - ya) / (yb - ya)       # where the edge meets the row of centres
        # a crossing counts for every pixel centre at or to the right of it: column ceil(cross - 0.5) onwards
        col = np.clip(np.ceil(cross - 0.5) - x0, 0, w).astype(np.int64)
        steps = np.bincount((row - y0) * (w + 1) + col, weights=self._turn[use][edge], minlength=h * (w + 1))
        return np.rint(np.cumsum(steps.reshape(h, w + 1), axis=1)[:, :w]) != 0


def _halo(fh: BinaryIO, url: str, layers: list[str]) -> tuple[list[list[_Region]], str]:
    """The regions of each named layer (Annotation/@Name) of a HALO annotation file, in the order of `layers`,
    and what the file offers: its layer names with their region counts, in file order, as text for an error."""
    offered: dict[str, int] = {}                    # layer name -> its number of regions, in file order
    found: dict[str, list[_Region]] = {name: [] for name in layers}
    name, depth = "", 0
    try:
        for event, el in ElementTree.iterparse(fh, events=("start", "end")):
            if event == "start":
                depth += 1
                if depth == 1 and el.tag != "Annotations":
                    raise ValueError(f"{url}: the root element is <{el.tag}>, not <Annotations>: not a HALO "
                                     "annotation file")
                if el.tag == "Annotation":
                    name = el.get("Name", "")
                    offered.setdefault(name, 0)
                continue
            depth -= 1
            if el.tag != "Region":
                continue
            offered[name] = offered.get(name, 0) + 1
            if name in found:
                kind, negative = el.get("Type"), el.get("NegativeROA", "0")
                if kind != "Polygon" or negative not in ("0", "1"):
                    raise ValueError(f"{url}: layer {name!r} has a region of Type {kind!r}, NegativeROA "
                                     f"{negative!r}; only Polygon regions with NegativeROA 0 or 1 are read")
                try:
                    xy = np.array([(float(v.get("X")), float(v.get("Y"))) for v in el.iter("V")], np.float64)
                except (TypeError, ValueError):
                    raise ValueError(f"{url}: layer {name!r} has a vertex without a numeric X and Y") from None
                if not np.isfinite(xy).all():
                    raise ValueError(f"{url}: layer {name!r} has a vertex that is not a finite number")
                if len(xy) >= 3:                    # a point or a line holds no pixel
                    found[name].append(_Region(xy.reshape(-1, 2), negative == "1"))
            el.clear()                              # a file can hold millions of vertices: keep none as elements
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not well-formed XML ({e}); a HALO .annotations file is expected") from None
    has = ", ".join(f"{n!r} ({k} region{'' if k == 1 else 's'})" for n, k in offered.items()) or "no layers"
    has = f"{url} has these layers, in file order: {has}"
    missing = [n for n in layers if n not in offered]
    if missing:
        raise ValueError(f"no annotation layer named {missing}: {has}. params.layers takes the names as the file "
                         "spells them")
    return [found[n] for n in layers], has


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """(rows, columns) and the voxel size of the full-resolution level of an Aperio SVS: its first TIFF page."""
    with tifffile.TiffFile(fh) as tif:
        page = tif.pages[0]
        description = page.description or ""
        if not description.startswith("Aperio"):
            raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not "
                             "start with 'Aperio'); the pixel frame of HALO vertices is only known for an SVS")
        shape = (int(page.imagelength), int(page.imagewidth))
    found = MPP.search(description)
    try:
        mpp = float(found.group(1)) if found else 0.0
    except ValueError:
        mpp = 0.0
    return shape, ({"y": mpp * 1e3, "x": mpp * 1e3} if mpp > 0 else None)


class _Layers:
    """Named HALO layers on a slide's grid: pixel (y, x) holds the 1-based position, in `layers`, of the layer
    in which more positive than negative regions hold its centre; 0 where there is none."""

    def __init__(self, layers: list[list[_Region]], shape: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        self._layers = layers
        self.axes, self.shape, self.dtype = "yx", shape, np.dtype("uint8")
        self.voxel_size_nm = voxel_size_nm
        self.access = "chunk"           # a read costs what its region holds; the annotation file was read at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        rows = max(1, BAND // (x1 - x0 + 1))
        for a in range(y0, y1 if out.size else y0, rows):
            b = min(y1, a + rows)
            for i, regions in enumerate(self._layers, 1):   # in the order of `layers`: where two overlap, the later
                depth = None                                # positive regions minus negative ones, per pixel
                for r in regions:
                    c0, c1, d0, d1 = max(a, r.y0), min(b, r.y1), max(x0, r.x0), min(x1, r.x1)
                    if c0 >= c1 or d0 >= d1:
                        continue
                    if depth is None:
                        depth = np.zeros((b - a, x1 - x0), np.int32)
                    part = depth[c0 - a:c1 - a, d0 - x0:d1 - x0]
                    if r.negative:
                        part -= r.holds(c0, c1, d0, d1)
                    else:
                        part += r.holds(c0, c1, d0, d1)
                if depth is not None:
                    out[a - y0:b - y0][depth > 0] = i
        return np.array(out[yi][..., xi])


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a server that states no size or ignores Range: the file is staged whole
        return open(io.fetch(url), "rb")


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 2:
        raise ValueError("urls must be exactly two, in any order: one Aperio SVS and the HALO .annotations XML "
                         f"drawn on it; got {len(src.urls)}")
    layers = src.params.get("layers")
    named = (isinstance(layers, list) and 0 < len(layers) <= 255 and all(isinstance(n, str) for n in layers)
             and len(set(layers)) == len(layers))
    grid = regions = None
    has = ""
    for url in src.urls:
        with _open(io, url) as fh:
            head = fh.read(64)
            fh.seek(0)
            if head[:2] in (b"II", b"MM") and grid is None:
                grid = _grid(fh, url)
            elif head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<" and regions is None:
                regions, has = _halo(fh, url, layers if named else [])
            else:
                raise ValueError(f"{url} starts with {head[:4]!r}: urls must be one Aperio SVS (a TIFF) and one "
                                 "HALO .annotations file (XML), in any order")
    if not named:       # said after the file was read, so that the error lists the names to choose from
        raise ValueError("params.layers is required: a list of 1 to 255 distinct annotation layer names, the "
                         f"first is id 1; got {str(layers)[:200]!r}. {has}")
    return _Layers(regions, *grid)
