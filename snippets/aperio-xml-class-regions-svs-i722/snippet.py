"""The regions of an Aperio ImageScope annotation XML file, filled as yx uint8 semantic class ids on the
full-resolution pixel grid of the Aperio SVS slide they were drawn on.

Two urls, in any order: the SVS (only the tags of its first TIFF page are read, for the shape; never a pixel) and
the annotation file, `<Annotations MicronsPerPixel>` holding `<Annotation>` layers of `<Region>` outlines whose
`<Vertex X Y>` are level-0 pixels of the slide. The class of a region is its `Text` attribute, or, where that is
empty, the `Value` of its `<Attributes><Attribute>`; a pixel holds the 1-based position in `params.classes` of
the class of the region that encloses its centre, 0 where none does. A slide is some 50,000 pixels on a side, so
a read fills only the rows and columns it is asked for.
"""
import math
from collections import Counter
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BAND = 1 << 22      # a read is filled over at most about this many pixels at a time


class _Outline:
    """One region: the edges of its closed outline in level-0 pixel coordinates (x right, y down, an integer
    coordinate being a pixel corner) and the class id it is filled with."""

    def __init__(self, xy: np.ndarray, label: int):
        self.label = label
        xa, ya = xy[:, 0], xy[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)           # the last vertex is joined to the first
        self.y0, self.x0 = math.floor(ya.min()), math.floor(xa.min())      # the pixels it can hold:
        self.y1, self.x1 = math.ceil(ya.max()), math.ceil(xa.max())        # rows [y0, y1), columns [x0, x1)
        sloped = ya != yb                                   # a horizontal edge crosses no row of pixel centres
        self._xa, self._ya, self._xb, self._yb = xa[sloped], ya[sloped], xb[sloped], yb[sloped]
        self._turn = np.where(self._yb > self._ya, 1.0, -1.0)
        # an edge crosses the rows of pixel centres r0 <= r < r1
        self._r0 = np.ceil(np.minimum(self._ya, self._yb) - 0.5)
        self._r1 = np.ceil(np.maximum(self._ya, self._yb) - 0.5)

    def holds(self, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """Bool (len(rows), len(cols)): the pixels of the given rows and columns (ascending) whose centre
        (x + 0.5, y + 0.5) the outline winds around, in either direction and any number of times."""
        h, w = len(rows), len(cols)
        first = np.searchsorted(rows, self._r0)             # the wanted rows that each edge crosses
        n = np.searchsorted(rows, self._r1) - first
        use = n > 0
        first, n = first[use], n[use]
        edge = np.repeat(np.arange(n.size), n)              # one entry per crossing of a wanted row
        i = first[edge] + np.arange(edge.size) - np.repeat(np.cumsum(n) - n, n)
        xa, ya, xb, yb = (v[use][edge] for v in (self._xa, self._ya, self._xb, self._yb))
        cross = xa + (xb - xa) * (rows[i] + 0.5 - ya) / (yb - ya)       # where the edge meets the row of centres
        # a crossing counts for every pixel centre at or to the right of it: column ceil(cross - 0.5) onwards
        j = np.searchsorted(cols, np.ceil(cross - 0.5))
        steps = np.bincount(i * (w + 1) + j, weights=self._turn[use][edge], minlength=h * (w + 1))
        return np.rint(np.cumsum(steps.reshape(h, w + 1), axis=1)[:, :w]) != 0


def _wanted(key: int | slice, n: int) -> tuple[np.ndarray, int | slice]:
    """What `key` asks of an axis of length n: (its indices in ascending order, how the filled axis is then
    indexed to give them as asked: an int index drops the axis, a negative step reverses it)."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        return (idx[::-1], slice(None, None, -1)) if idx.size > 1 and idx[0] > idx[-1] else (idx, slice(None))
    k = int(key) + (n if key < 0 else 0)
    if not 0 <= k < n:
        raise IndexError(f"index {key} is outside an axis of length {n}")
    return np.array([k]), 0


class _Classes:
    """Class regions on a slide's grid: pixel (y, x) holds the class id of the region whose outline winds around
    its centre, 0 where there is none. Where regions of two classes overlap, the higher id keeps the pixel."""

    def __init__(self, outlines: list[_Outline], shape: tuple[int, int], voxel_size_nm: dict[str, float] | None):
        self._outlines = sorted(outlines, key=lambda r: r.label)    # painted in this order: the higher id last
        self.axes, self.shape, self.dtype = "yx", shape, np.dtype("uint8")
        self.voxel_size_nm = voxel_size_nm
        self.access = "chunk"           # a read costs what its region holds; both files were read at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, ykey = _wanted(region.get("y", slice(None)), self.shape[0])
        cols, xkey = _wanted(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((len(rows), len(cols)), self.dtype)
        step = max(1, BAND // (len(cols) + 1))
        for a in range(0, len(rows) if len(cols) else 0, step):
            band = rows[a:a + step]
            for r in self._outlines:
                i0, i1 = np.searchsorted(band, (r.y0, r.y1))        # the part of the band inside its bounding box
                j0, j1 = np.searchsorted(cols, (r.x0, r.x1))
                if i0 < i1 and j0 < j1:
                    out[a + i0:a + i1, j0:j1][r.holds(band[i0:i1], cols[j0:j1])] = r.label
        return np.array(out[ykey][..., xkey])     # a copy: contiguous, and 0-d when both are indexes


def _class_ids(classes: object) -> dict[str, int] | None:
    """params.classes as {class name: id}, the id being the 1-based position of the entry that holds the name;
    None when it is not a list of 1 to 255 entries, each a name or a list of names, no name twice."""
    if not isinstance(classes, list) or not 0 < len(classes) <= 255:
        return None
    ids: dict[str, int] = {}
    for k, entry in enumerate(classes, 1):
        names = entry if isinstance(entry, list) else [entry]
        if not names or not all(isinstance(n, str) for n in names):
            return None
        for name in names:
            if name.strip() in ids:
                return None
            ids[name.strip()] = k
    return ids


def _class_name(region: ElementTree.Element, url: str) -> str:
    """The class a region states: its Text, or the Value of its <Attribute> where Text is empty; '' when it
    states neither. Stating two different names raises."""
    text = (region.get("Text") or "").strip()
    values = [(a.get("Value") or "").strip() for a in region.findall("Attributes/Attribute")]
    names = list(dict.fromkeys(n for n in [text] + values if n))
    if len(names) > 1:
        raise ValueError(f"{url}: <Region Id={region.get('Id')!r}> states more than one class: Text {text!r} and "
                         f"<Attribute> Value(s) {[v for v in values if v]}; this snippet does not choose between "
                         "them")
    return names[0] if names else ""


def _regions(data: bytes, url: str) -> tuple[list[tuple[str, np.ndarray]], float | None]:
    """(the regions of an annotation file in document order, each as (class name, (n, 2) x, y vertices in level-0
    pixels); its MicronsPerPixel, or None when it states none)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not well-formed XML ({e}); an Aperio ImageScope annotation file is "
                         "expected") from None
    if root.tag != "Annotations":
        raise ValueError(f"{url}: root element <{root.tag}>, not the <Annotations> of an Aperio ImageScope "
                         "annotation file")
    regions = root.findall("Annotation/Regions/Region")
    if len(regions) != sum(1 for _ in root.iter("Region")):
        raise ValueError(f"{url}: holds <Region> elements outside <Annotations>/<Annotation>/<Regions>; this "
                         "snippet does not leave them out silently")
    kinds = Counter((r.get("Type", "0"), r.get("NegativeROA", "0")) for r in regions)
    if set(kinds) - {("0", "0")}:
        raise ValueError(f"{url}: regions by (Type, NegativeROA): count = {dict(kinds)}; this snippet fills the "
                         "outlines of Type 0 (freehand or polygon) with NegativeROA 0 only: what a rectangle, an "
                         "ellipse or a negative region means for the classes is not known from the files it was "
                         "written for, and it does not leave regions out silently")
    out = []
    for r in regions:
        try:
            xy = np.array([[float(v.get("X", "")), float(v.get("Y", ""))] for v in r.findall("Vertices/Vertex")],
                          np.float64).reshape(-1, 2)
        except ValueError:
            xy = np.full((1, 2), np.nan)
        if not np.isfinite(xy).all():
            raise ValueError(f"{url}: <Region Id={r.get('Id')!r}> has a <Vertex> whose X and Y are not numbers")
        out.append((_class_name(r, url), xy))
    try:
        microns = float(root.get("MicronsPerPixel", ""))
    except ValueError:
        microns = 0.0
    return out, microns if math.isfinite(microns) and microns > 0 else None


def _grid(fh: BinaryIO, url: str) -> tuple[int, int]:
    """(rows, columns) of the full-resolution level of an Aperio SVS: its first TIFF page."""
    try:
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages.first
            description = page.description or ""
            shape = (int(page.imagelength), int(page.imagewidth))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the slide must be an Aperio SVS") from None
    if not description.startswith("Aperio"):
        raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not start with "
                         "'Aperio'); the pixel frame of ImageScope vertices is only known for an SVS")
    return shape


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        return io.fetch(url).open("rb")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 2:
        raise ValueError("urls must be exactly two files, in any order: one Aperio SVS and the ImageScope "
                         f"annotation XML drawn on it; got {len(urls)}")
    grid = regions = None
    xml = ""
    for url in urls:
        with _open(io, url) as fh:
            head = fh.read(64)
            fh.seek(0)
            if head[:2] in (b"II", b"MM") and grid is None:
                grid = _grid(fh, url)
            elif head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<" and regions is None:
                regions, xml = _regions(fh.read(), url), url
            else:
                raise ValueError(f"{url} starts with {head[:4]!r}: urls must be one Aperio SVS (a TIFF) and one "
                                 "ImageScope annotation file (XML), in any order")
    shape, (found, microns) = grid, regions
    count = Counter(name for name, _ in found)
    has = (f"{xml} has these class names (a region's Text, or the Value of its <Attribute> where Text is empty; "
           "'' is a region that states neither), with their numbers of regions: "
           + (", ".join(f"{n!r} ({k})" for n, k in count.items()) or "none, it has no region"))
    # said after the file was read, so that the error lists the names to choose from
    ids = _class_ids(src.params.get("classes"))
    if ids is None:
        raise ValueError("params.classes is required: a list of 1 to 255 entries, each a class name or a list of "
                         "the names that spell one class, no name twice; the first entry is id 1; got "
                         f"{str(src.params.get('classes'))[:200]!r}. {has}")
    missing = [n for n in count if n not in ids]
    if missing:
        raise ValueError(f"params.classes does not list {missing}. {has}. Every name the file has must be in "
                         "params.classes, spelled as the file spells it; names of one class go in one entry, "
                         "as a list")
    outside = [k for k, (_, xy) in enumerate(found, 1) if len(xy) and (
        xy[:, 0].max() <= 0 or xy[:, 1].max() <= 0 or xy[:, 0].min() >= shape[1] or xy[:, 1].min() >= shape[0])]
    if outside:
        raise ValueError(f"{xml}: {len(outside)} of {len(found)} regions lie wholly outside the slide's "
                         f"{shape[0]} x {shape[1]} (rows x columns) pixels, the first is region {outside[0]}; "
                         "the annotation file was not drawn on this slide's full-resolution level")
    outlines = [_Outline(xy, ids[name]) for name, xy in found if len(xy) >= 3]     # a point or a line holds no pixel
    # the pixel size is the annotation file's: an SVS states one too, but not reliably (see the README)
    return _Classes(outlines, shape, {"y": microns * 1e3, "x": microns * 1e3} if microns else None)
