"""The polygons of an ASAP annotation XML file, filled as yx uint8 semantic class ids on the full-resolution
pixel grid of the Aperio SVS slide they were drawn on.

Two urls, in any order: the SVS (only the tags of its first TIFF page are read, for the shape and the pixel size;
never a pixel) and the annotation file, `<ASAP_Annotations><Annotations>` holding `<Annotation Name Type="Polygon"
PartOfGroup="None">` elements whose `<Coordinates><Coordinate Order X Y>` are level-0 pixels of the slide. The
class of a polygon is its `Name`; a pixel holds the 1-based position in `params.classes` of the class of the
polygon that encloses its centre, 0 where none does, and where polygons of two classes overlap the later entry of
`classes` keeps the pixel. A slide is tens of thousands of pixels on a side, so a read fills only the rows and
columns it is asked for.
"""
import math
import re
from collections import Counter
from typing import BinaryIO
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BAND = 1 << 22      # a read is filled over at most about this many pixels at a time
# Aperio ImageDescription: "...|AppMag = 40|MPP = 0.265018|..."; a number written otherwise (a decimal comma) is not read
MPP = re.compile(r"\|\s*MPP\s*=\s*([0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*(?:\||$)")


class _Outline:
    """One polygon: the edges of its closed outline in level-0 pixel coordinates (x right, y down, an integer
    coordinate being a pixel corner) and the class id it is filled with."""

    def __init__(self, xy: np.ndarray, label: int):
        self.label = label
        xa, ya = xy[:, 0], xy[:, 1]
        xb, yb = np.roll(xa, -1), np.roll(ya, -1)           # the last coordinate is joined to the first
        self.y0, self.x0 = math.floor(ya.min()), math.floor(xa.min())      # the pixels it can hold:
        self.y1, self.x1 = math.ceil(ya.max()), math.ceil(xa.max())        # rows [y0, y1), columns [x0, x1)
        sloped = ya != yb                                   # a horizontal edge crosses no row of pixel centres
        self._xa, self._ya, self._xb, self._yb = xa[sloped], ya[sloped], xb[sloped], yb[sloped]
        self._turn = np.where(self._yb > self._ya, 1.0, -1.0)
        # an edge crosses the rows of pixel centres r0 <= r < r1 (its upper end counts, its lower end does not)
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
    """Class polygons on a slide's grid: pixel (y, x) holds the class id of the polygon whose outline winds
    around its centre, 0 where there is none. Where polygons of two classes overlap, the higher id keeps the
    pixel."""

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
    None when it is not a list of 1 to 255 entries, each a name or a list of names, no name twice. A name is a
    string, or a whole number as YAML reads an unquoted `1`, which names the polygons called '1'."""
    if not isinstance(classes, list) or not 0 < len(classes) <= 255:
        return None
    ids: dict[str, int] = {}
    for k, entry in enumerate(classes, 1):
        names = entry if isinstance(entry, list) else [entry]
        if not names or not all(isinstance(n, (str, int)) and not isinstance(n, bool) for n in names):
            return None
        for name in names:
            name = str(name).strip()
            if name in ids:
                return None
            ids[name] = k
    return ids


def _counts(count: Counter) -> str:
    return ", ".join(f"{n!r} ({k})" for n, k in count.items()) or "none"


def _polygons(data: bytes, url: str) -> list[tuple[str, np.ndarray]]:
    """The polygons of an ASAP annotation file in document order, each as (class name: its Name, (n, 2) x, y
    coordinates in level-0 pixels, taken in their Order)."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: XML with a DOCTYPE or entity declaration is refused")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{url}: not well-formed XML ({e}); an ASAP annotation file is expected") from None
    if root.tag != "ASAP_Annotations":
        raise ValueError(f"{url}: root element <{root.tag}>, not the <ASAP_Annotations> of an ASAP annotation "
                         "file")
    found = root.findall("Annotations/Annotation")
    if len(found) != sum(1 for _ in root.iter("Annotation")):
        raise ValueError(f"{url}: holds <Annotation> elements outside <ASAP_Annotations>/<Annotations>; this "
                         "snippet does not leave them out silently")
    types = Counter(a.get("Type", "") for a in found)
    if set(types) - {"Polygon"}:
        raise ValueError(f"{url}: annotations by Type: count = {_counts(types)}; this snippet fills the outlines "
                         "of Type 'Polygon' only: what a Dot, a PointSet, a Spline, a Rectangle or a measurement "
                         "means for the classes is not known from the files it was written for, and it does not "
                         "leave annotations out silently")
    groups = Counter(a.get("PartOfGroup", "None") for a in found)
    if set(groups) - {"None"}:
        names = Counter((a.get("Name") or "").strip() for a in found)
        raise ValueError(f"{url}: annotations by PartOfGroup: count = {_counts(groups)}, by Name: count = "
                         f"{_counts(names)}; this snippet takes the class of a polygon from its Name, which is "
                         "where the files it was written for state it (their PartOfGroup is 'None' throughout). "
                         "Whether the group or the name is the class of a grouped annotation, and what a group "
                         "inside a group means, is not known from them, so a file with groups is refused")
    out = []
    for k, a in enumerate(found, 1):
        said = f"{url}: <Annotation Name={a.get('Name')!r}> (number {k} in the file)"
        points = a.findall("Coordinates/Coordinate")
        try:
            order = [int(p.get("Order", "")) for p in points]
        except ValueError:
            raise ValueError(f"{said} has a <Coordinate> whose Order is not a whole number") from None
        if len(set(order)) != len(order):
            raise ValueError(f"{said} has two <Coordinate> elements with the same Order")
        try:
            xy = np.array([[float(p.get("X", "")), float(p.get("Y", ""))] for p in points],
                          np.float64).reshape(-1, 2)
        except ValueError:
            xy = np.full((1, 2), np.nan)
        if not np.isfinite(xy).all():
            raise ValueError(f"{said} has a <Coordinate> whose X and Y are not numbers")
        out.append(((a.get("Name") or "").strip(), xy[np.argsort(order, kind="stable")]))
    return out


def _grid(fh: BinaryIO, url: str) -> tuple[tuple[int, int], float | None]:
    """((rows, columns) of the full-resolution level of an Aperio SVS: its first TIFF page; the pixel size in
    micrometres that page's description states as MPP, or None when it states no positive number)."""
    try:
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages.first
            description = page.description or ""
            shape = (int(page.imagelength), int(page.imagewidth))
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the slide must be an Aperio SVS") from None
    if not description.startswith("Aperio"):
        raise ValueError(f"{url}: a TIFF, but not an Aperio SVS (its first page's description does not start with "
                         "'Aperio'); the pixel frame of the annotation's coordinates is only known for an SVS")
    mpp = MPP.search(description)
    microns = float(mpp.group(1)) if mpp else 0.0
    return shape, microns if math.isfinite(microns) and microns > 0 else None


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        return io.fetch(url).open("rb")


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(urls) != 2:
        raise ValueError("urls must be exactly two files, in any order: one Aperio SVS and the ASAP annotation "
                         f"XML drawn on it; got {len(urls)}")
    grid = found = None
    xml = ""
    for url in urls:
        with _open(io, url) as fh:
            head = fh.read(64)
            fh.seek(0)
            if head[:2] in (b"II", b"MM") and grid is None:
                grid = _grid(fh, url)
            elif head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<" and found is None:
                found, xml = _polygons(fh.read(), url), url
            else:
                raise ValueError(f"{url} starts with {head[:4]!r}: urls must be one Aperio SVS (a TIFF) and one "
                                 "ASAP annotation file (XML), in any order")
    shape, microns = grid
    count = Counter(name for name, _ in found)
    has = (f"{xml} has these class names (the Name of an <Annotation>; '' is one without a name), with their "
           f"numbers of polygons: {_counts(count)}" + ("" if count else ", it has no annotation"))
    # said after the file was read, so that the error lists the names to choose from
    ids = _class_ids(src.params.get("classes"))
    if ids is None:
        raise ValueError("params.classes is required: a list of 1 to 255 entries, each a class name or a list of "
                         "the names that make one class, no name twice; the first entry is id 1; got "
                         f"{str(src.params.get('classes'))[:200]!r}. {has}")
    missing = [n for n in count if n not in ids]
    if missing:
        raise ValueError(f"params.classes does not list {missing}. {has}. Every name the file has must be in "
                         "params.classes, spelled as the file spells it; names of one class go in one entry, "
                         "as a list")
    outside = [k for k, (_, xy) in enumerate(found, 1) if len(xy) and (
        xy[:, 0].max() <= 0 or xy[:, 1].max() <= 0 or xy[:, 0].min() >= shape[1] or xy[:, 1].min() >= shape[0])]
    if outside:
        raise ValueError(f"{xml}: {len(outside)} of {len(found)} polygons lie wholly outside the slide's "
                         f"{shape[0]} x {shape[1]} (rows x columns) pixels, the first is annotation number "
                         f"{outside[0]} in the file; the annotation file was not drawn on this slide's "
                         "full-resolution level")
    outlines = [_Outline(xy, ids[name]) for name, xy in found if len(xy) >= 3]     # a point or a line holds no pixel
    # the pixel size is the slide's: an ASAP annotation file states none
    return _Classes(outlines, shape, {"y": microns * 1e3, "x": microns * 1e3} if microns else None)
