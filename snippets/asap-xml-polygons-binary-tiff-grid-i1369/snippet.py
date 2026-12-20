"""The polygons of one ASAP annotation XML file, filled as a binary yx uint8 mask (1 inside any polygon, 0
elsewhere) on the full-resolution pixel grid of the TIFF slide they were drawn on; and, with `array: slide`,
that slide's full-resolution page itself, as the raw the mask pairs with.

Two files: the slide, a TIFF or BigTIFF whose first page is its full-resolution level, and the annotation file,
`<ASAP_Annotations><Annotations>` holding `<Annotation Name Type="Polygon" PartOfGroup>` elements whose
`<Coordinates><Coordinate Order X Y>` are level-0 pixels of the slide (X the column, Y the row). They are bound
as two urls in any order, or as one url, the annotation file, with the slide's url in `params.slide`: a binding's
urls are on the record's hosts, and a record of annotations alone does not have the host of the slides they were
drawn on. Both files are read through `io` either way, so the job's host allowlist and byte cap hold for both.

The mask (the default): every polygon is filled with 1 whatever its Name and its PartOfGroup: what the file
annotates is said by the file (its folder and prefix), not by its groups, and the binding makes one label array
of each file. A pixel is filled as ASAP's own converter (AnnotationToMask) fills it: when the closed outline
winds around the point (column, row), an integer coordinate being a pixel centre. A slide is a hundred thousand
pixels on a side, so a read fills only the rows and columns it is asked for, and of the slide only the tags of
its first page are read, for the shape.

The slide (`array: slide`): its first page, cyx for an RGB page and yx for a grey one, read by range requests
for the tiles (or strips) that hold a requested row and column and decoded one by one with tifffile's segment
decoder (JPEG with the page's shared JPEGTables, YCbCr to RGB); never a whole page. The annotation file is read
all the same and must lie on the slide, so a raw is the slide of the file it is bound with.
"""
import math
import time
from collections import Counter
from typing import BinaryIO, Callable, TypeVar
from xml.etree import ElementTree

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

BAND = 1 << 22      # a read is filled over at most about this many pixels at a time
ATTEMPTS = 4        # tries per step that makes requests
T = TypeVar("T")


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a timeout, a connection dropped or
    cut inside a body), 5xx/429 answers, and a zip whose directory did not arrive whole (BadZipFile: Zenodo
    answers a range request with an error page now and then). Told by class name, since a snippet may not import
    the client."""
    names = {c.__name__ for c in type(e).__mro__}
    status = getattr(getattr(e, "response", None), "status_code", None)
    return bool(names & {"TransportError", "BadZipFile"}) or (
        "HTTPStatusError" in names and isinstance(status, int) and (status >= 500 or status == 429))


def _retry(step: Callable[[], T]) -> T:
    """`step()`, tried up to ATTEMPTS times while it fails in transit; any other error is raised at once."""
    for attempt in range(ATTEMPTS):
        try:
            return step()
        except Exception as e:      # BudgetExceeded, HostNotAllowed, ValueError: not transient
            if attempt == ATTEMPTS - 1 or not _transient(e):
                raise
            time.sleep(2 ** attempt)
    raise AssertionError("unreachable")


class _Outlines:
    """The closed outlines of a file's polygons, in level-0 pixel coordinates (x right, y down, an integer
    coordinate being the centre of a pixel), kept as the edges of all of them in one set of arrays with the
    slice of it that is each outline's."""

    def __init__(self, polygons: list[np.ndarray]):
        xa = [xy[:, 0] for xy in polygons]
        ya = [xy[:, 1] for xy in polygons]
        xb = [np.roll(v, -1) for v in xa]                   # the last coordinate is joined to the first
        yb = [np.roll(v, -1) for v in ya]
        sloped = [a != b for a, b in zip(ya, yb)]           # a horizontal edge crosses no row of pixel centres
        cat = lambda parts: np.concatenate([p[s] for p, s in zip(parts, sloped)]) if parts else np.zeros(0)
        self._xa, self._ya, self._xb, self._yb = cat(xa), cat(ya), cat(xb), cat(yb)
        self._turn = np.where(self._yb > self._ya, 1.0, -1.0)
        # an edge crosses the rows of pixel centres r0 <= r < r1: its end of lower y counts, the other does not
        self._r0 = np.ceil(np.minimum(self._ya, self._yb)).astype(np.int64)
        self._r1 = np.ceil(np.maximum(self._ya, self._yb)).astype(np.int64)
        ends = np.cumsum([int(s.sum()) for s in sloped], dtype=np.int64)
        self._first, self._end = ends - np.diff(ends, prepend=0), ends     # outline k's edges: [first, end)
        # the pixels an outline can hold, rows [y0, y1) and columns [x0, x1): those whose centre lies strictly
        # inside its bounding box. The fill rule alone would also give the pixels on a horizontal edge that is
        # the outline's top and on its rightmost corner; the deposit's ASAP masks leave them out (README)
        self._y0 = np.array([math.floor(v.min()) + 1 for v in ya], np.int64)
        self._y1 = np.array([math.ceil(v.max()) for v in ya], np.int64)
        self._x0 = np.array([math.floor(v.min()) + 1 for v in xa], np.int64)
        self._x1 = np.array([math.ceil(v.max()) for v in xa], np.int64)

    def fill(self, out: np.ndarray, rows: np.ndarray, cols: np.ndarray) -> None:
        """Set to 1 the entries of `out` (len(rows), len(cols)) whose pixel, of the given rows and columns
        (ascending), lies inside an outline."""
        if not len(rows) or not len(cols) or not len(self._y0):
            return
        near = np.flatnonzero((self._y0 <= rows[-1]) & (self._y1 > rows[0])
                              & (self._x0 <= cols[-1]) & (self._x1 > cols[0]))
        for k in near:
            i0, i1 = np.searchsorted(rows, (self._y0[k], self._y1[k]))      # the part inside its bounding box
            j0, j1 = np.searchsorted(cols, (self._x0[k], self._x1[k]))
            if i0 < i1 and j0 < j1:
                edges = slice(self._first[k], self._end[k])
                out[i0:i1, j0:j1][self._holds(edges, rows[i0:i1], cols[j0:j1])] = 1

    def _holds(self, edges: slice, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """Bool (len(rows), len(cols)): the pixels of the given rows and columns (ascending) around whose centre
        (column, row) the outline of these edges winds, in either direction and any number of times."""
        h, w = len(rows), len(cols)
        first = np.searchsorted(rows, self._r0[edges])      # the wanted rows that each edge crosses
        n = np.searchsorted(rows, self._r1[edges]) - first
        use = np.flatnonzero(n > 0)
        first, n = first[use], n[use]
        use += edges.start
        edge = np.repeat(np.arange(n.size), n)              # one entry per crossing of a wanted row
        i = first[edge] + np.arange(edge.size) - np.repeat(np.cumsum(n) - n, n)
        xa, ya, xb, yb = (v[use][edge] for v in (self._xa, self._ya, self._xb, self._yb))
        cross = xa + (xb - xa) * (rows[i] - ya) / (yb - ya)             # where the edge meets the row of centres
        # a crossing counts for every pixel centre to the right of it, and not for one that lies on it: column
        # floor(cross) + 1 onwards. This is the rule the deposit's ASAP masks follow (README, "Tested on")
        j = np.searchsorted(cols, np.floor(cross) + 1)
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


class _Mask:
    """Polygons on a slide's grid: pixel (y, x) is 1 where an outline winds around its centre, 0 elsewhere."""

    def __init__(self, outlines: _Outlines, shape: tuple[int, int]):
        self._outlines = outlines
        self.axes, self.shape, self.dtype = "yx", shape, np.dtype("uint8")
        self.voxel_size_nm = None       # an ASAP file states none, and the slide's reader reports none either
        self.access = "chunk"           # a read costs what its region holds; both files were read at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, ykey = _wanted(region.get("y", slice(None)), self.shape[0])
        cols, xkey = _wanted(region.get("x", slice(None)), self.shape[1])
        out = np.zeros((len(rows), len(cols)), self.dtype)
        step = max(1, BAND // (len(cols) + 1))
        for a in range(0, len(rows) if len(cols) else 0, step):
            self._outlines.fill(out[a:a + step], rows[a:a + step], cols)
        return np.array(out[ykey][..., xkey])     # a copy: contiguous, and 0-d when both are indexes


class _Slide:
    """The first page of a TIFF slide, read segment by segment: cyx for an RGB page, yx for a grey one."""

    def __init__(self, io: IO, url: str):
        self._io, self._url = io, url
        self._page_shape, self.dtype = _retry(self._header)
        ny, nx = self._page_shape[:2]
        self._samples: int = self._page_shape[2] if len(self._page_shape) == 3 else 0     # 0: a grey page
        self.shape: tuple[int, ...] = (self._samples, ny, nx) if self._samples else (ny, nx)
        self.axes = "cyx" if self._samples else "yx"
        self.voxel_size_nm = None       # plain TIFF resolution tags describe print size, not pixels
        self.access = "chunk"           # a read costs the segments that hold its rows and columns

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        rows, ykey = _wanted(region.get("y", slice(None)), self._page_shape[0])
        cols, xkey = _wanted(region.get("x", slice(None)), self._page_shape[1])
        chans, ckey = _wanted(region.get("c", slice(None)), self._samples or 1) if self._samples else (
            np.arange(1), 0)
        if len(rows) and len(cols) and len(chans):
            out = _retry(lambda: self._pixels(rows, cols))          # (rows, columns, samples or 1)
        else:
            out = np.zeros((len(rows), len(cols), self._samples or 1), self.dtype)
        return np.array(np.moveaxis(out, 2, 0)[chans][ckey, ykey, xkey])

    def _tiff(self) -> tifffile.TiffFile:
        return tifffile.TiffFile(_open(self._io, self._url))

    def _page(self, tif: tifffile.TiffFile) -> tifffile.TiffPage:
        """The first page of the file, checked to be one this snippet reads segment by segment."""
        page = tif.pages.first
        if not isinstance(page, tifffile.TiffPage) or page.axes not in ("YX", "YXS"):
            raise ValueError(f"{self._url}: its first page has tifffile axes {getattr(page, 'axes', None)!r} "
                             f"{tuple(page.shape)}; params.array 'slide' reads a grey (YX) or RGB (YXS) page")
        if page.planarconfig != 1 and page.samplesperpixel > 1:
            raise ValueError(f"{self._url}: its first page stores its samples in separate planes "
                             "(PlanarConfiguration 2); params.array 'slide' reads interleaved samples only")
        if len(page.dataoffsets) != len(page.databytecounts):
            raise ValueError(f"{self._url}: its first page has {len(page.dataoffsets)} segment offsets and "
                             f"{len(page.databytecounts)} byte counts")
        return page

    def _header(self) -> tuple[tuple[int, ...], np.dtype]:
        with self._tiff() as tif:
            page = self._page(tif)
            return tuple(int(n) for n in page.shape), np.dtype(page.dtype)

    def _pixels(self, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        """The pixels of the given rows and columns (ascending) as (len(rows), len(cols), samples or 1), from
        the segments that hold one of each; a segment the file does not store reads as the page's nodata."""
        with self._tiff() as tif:
            page = self._page(tif)
            if tuple(page.shape) != self._page_shape or np.dtype(page.dtype) != self.dtype:
                raise ValueError(f"{self._url}: its first page is now {page.dtype} {tuple(page.shape)}, it was "
                                 f"{self.dtype} {self._page_shape} at open; the file changed")
            th, tw = page.chunks[:2]                # tile, or strip (rows per strip x the page's width)
            across = -(-self._page_shape[1] // tw)  # segments per row of segments
            out = np.full((len(rows), len(cols), self._samples or 1), page.nodata, self.dtype)
            fh = tif.filehandle
            for ty in np.unique(rows // th).tolist():
                i0, i1 = np.searchsorted(rows, (ty * th, (ty + 1) * th))
                for tx in np.unique(cols // tw).tolist():
                    j0, j1 = np.searchsorted(cols, (tx * tw, (tx + 1) * tw))
                    index = ty * across + tx
                    offset, count = page.dataoffsets[index], page.databytecounts[index]
                    if count == 0:                  # a segment the file does not store: nodata
                        continue
                    fh.seek(offset)
                    data = fh.read(count)
                    if len(data) != count:
                        raise ValueError(f"{self._url}: file ends inside segment {index} of its first page")
                    segment, (_, _, sy, sx, _), (_, h, w, _) = page.decode(data, index, jpegtables=page.jpegtables)
                    if (sy, sx) != (ty * th, tx * tw):
                        raise ValueError(f"{self._url}: segment {index} of its first page is at y {sy}, x {sx}, "
                                         f"not at y {ty * th}, x {tx * tw} where its index puts it")
                    if rows[i1 - 1] - sy >= h or cols[j1 - 1] - sx >= w:
                        raise ValueError(f"{self._url}: segment {index} of its first page decodes to {h} x {w} "
                                         "pixels, fewer than the page's tags give it")
                    out[i0:i1, j0:j1] = np.asarray(segment).reshape(segment.shape[1], segment.shape[2], -1)[
                        np.ix_(rows[i0:i1] - sy, cols[j0:j1] - sx)]
        return out


def _counts(count: Counter) -> str:
    return ", ".join(f"{n!r} ({k})" for n, k in count.items()) or "none"


def _polygons(data: bytes, url: str, fill: bool) -> list[np.ndarray]:
    """The annotations of an ASAP annotation file in document order, each as (n, 2) x, y coordinates in level-0
    pixels, taken in their Order. With `fill` they are to be filled, and a file that holds an annotation which
    is not a Polygon is refused."""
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
    if fill and set(types) - {"Polygon"}:
        other = [f"number {k} (Type {a.get('Type', '')!r}, Name {a.get('Name')!r}, PartOfGroup "
                 f"{a.get('PartOfGroup')!r}, {len(a.findall('Coordinates/Coordinate'))} coordinates)"
                 for k, a in enumerate(found, 1) if a.get("Type", "") != "Polygon"]
        raise ValueError(f"{url}: annotations by Type: count = {_counts(types)}; this snippet fills the outlines "
                         "of Type 'Polygon' only and does not leave annotations out silently. Not filled: "
                         f"{'; '.join(other[:20])}{' ...' if len(other) > 20 else ''}. A Spline is a curve "
                         "through a few control points that ASAP draws smoothly, and no mask of the files this "
                         "was written for shows how one is filled; what a Dot, a PointSet, a Rectangle or a "
                         "measurement means for a mask is not known from them either. This file has no binary "
                         "label from this snippet: leave it out of the binding")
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
        out.append(xy[np.argsort(order, kind="stable")])
    return out


def _grid(fh: BinaryIO, url: str) -> tuple[int, int]:
    """(rows, columns) of the full-resolution level of a slide: the first page of its TIFF."""
    try:
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages.first
            shape, reduced = (int(page.imagelength), int(page.imagewidth)), bool(page.is_reduced)
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF file ({e}); the slide must be a TIFF or BigTIFF") from None
    if reduced:
        raise ValueError(f"{url}: its first page says it is a reduced copy of another page (NewSubfileType), so "
                         "it is not the slide's full-resolution level, whose pixels the annotation's coordinates "
                         "count")
    return shape


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        return io.fetch(url).open("rb")


def _read(io: IO, url: str, fill: bool) -> tuple[str, tuple[int, int] | list[np.ndarray] | bytes]:
    """What a url holds, told by its first bytes: ("tiff", the grid of its first page), ("xml", its annotations),
    or ("", its first bytes) for any other file."""
    with _open(io, url) as fh:
        head = fh.read(64)
        fh.seek(0)
        if head[:2] in (b"II", b"MM"):
            return "tiff", _grid(fh, url)
        if head.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
            return "xml", _polygons(fh.read(), url, fill)
        return "", head[:4]


FORMS = ("urls: [<slide>, <annotation file>] in any order, without params.slide; or urls: [<annotation file>] "
         "with params.slide: <the slide's url> (for a record whose hosts do not include the slide's)")


def open_array(src: Source, io: IO) -> Array:
    array = src.params.get("array", "mask")
    if array not in ("mask", "slide"):
        raise ValueError(f"params.array is {array!r}; it is one of 'mask' (the default: the annotation file's "
                         "polygons as a binary yx label on the slide's grid) and 'slide' (the slide's first "
                         "page itself, the raw that label pairs with)")
    slide = src.params.get("slide")
    if slide is not None and not (isinstance(slide, str) and "://" in slide):
        raise ValueError(f"params.slide is {slide!r}; it is the url of the slide's TIFF file. {FORMS}")
    urls = [u for url in src.urls for u in _retry(lambda: io.expand(url))]
    named = [] if slide is None else _retry(lambda: io.expand(slide))
    if len(urls) + len(named) != 2 or (slide is not None and len(named) != 1):
        raise ValueError("an array is exactly two files, the slide (a TIFF whose first page is its "
                         "full-resolution level) and the ASAP annotation XML drawn on it; got "
                         f"{len(urls)} file(s) in urls" + ("" if slide is None else f" and {len(named)} in "
                                                           "params.slide") + f". {FORMS}")
    shape = found = None
    xml = tiff = ""
    for url in sorted(urls + named, key=lambda u: "::" in u):       # a plain file before a member of a zip
        kind, value = _retry(lambda: _read(io, url, array == "mask"))
        if kind == "tiff" and shape is None:
            shape, tiff = value, url
        elif kind == "xml" and found is None:
            found, xml = value, url
        else:
            raise ValueError(f"{url} " + (f"starts with {value!r}" if not kind else f"is a second {kind} file")
                             + f": the two files must be one slide (a TIFF) and one ASAP annotation file (XML). "
                             f"{FORMS}")
    if named and tiff != named[0]:
        raise ValueError(f"params.slide {slide!r} is an XML file and {tiff} a TIFF; params.slide names the "
                         f"slide. {FORMS}")
    outside = [k for k, xy in enumerate(found, 1) if len(xy) and (
        xy[:, 0].max() < 0 or xy[:, 1].max() < 0 or xy[:, 0].min() > shape[1] - 1 or xy[:, 1].min() > shape[0] - 1)]
    if outside:
        raise ValueError(f"{xml}: {len(outside)} of {len(found)} annotations lie wholly outside the slide's "
                         f"{shape[0]} x {shape[1]} (rows x columns) pixels, the first is annotation number "
                         f"{outside[0]} in the file; the annotation file was not drawn on this slide's "
                         "full-resolution level")
    if array == "slide":
        return _Slide(io, tiff)
    return _Mask(_Outlines([xy for xy in found if len(xy) >= 3]), shape)   # a point or a line holds no pixel
