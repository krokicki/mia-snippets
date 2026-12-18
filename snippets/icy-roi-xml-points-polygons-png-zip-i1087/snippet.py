"""The ROIs of Icy XML files that lie beside PNG images in a zip, as exported from Cytomine, drawn on the images'
grid as class ids: the point ROIs as marked pixels, or the polygon ROIs as filled regions.

Icy saves the ROIs of an image in a file of the image's name with the extension `.xml`. Each url names one zip;
`params.glob` picks the XML files inside it, and the image of `<path>/<stem>.xml` is the member
`<path>/<stem>.png`. One file is one z plane, in the order of the image member names, which is the order of a
reader of the PNGs. An XML file is `<root>` with `<meta>` (pixelSizeX, pixelSizeY in micrometres) and `<rois>`,
one `<roi>` per ROI: `<classname>` is its kind (`...ROI2DPoint` with `<position>`, `...ROI2DPolygon` with
`<points>`), `<properties><cytomine.terms>` its class name, and `<pos_x>`, `<pos_y>` are the column and the row
in pixels of the image, with fractions, counted from the image's top left corner.

`params.rois` chooses the kind that is drawn and `params.classes` the classes: a pixel holds the 1-based position
of its ROI's class in that list, 0 where there is no ROI. `open_array` reads the zip's directory, the first
image's PNG header and every XML file (they are text and small), so that it can name every class the files hold;
`read` draws the ROIs that reach into the region it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

POINT, POLYGON = "ROI2DPoint", "ROI2DPolygon"   # the last part of an ROI's <classname>, e.g. plugins.kernel.roi.roi2d.ROI2DPoint
KINDS = {"points": POINT, "polygons": POLYGON}  # params.rois and the kind it draws
TERMS = "cytomine.terms"                        # the property that holds an ROI's class name
OUTSIDE = ("drop", "nearest")
UNCLASSED = ("skip", "name")
MAX_RADIUS = 255
MAX_CLASSES = 255                               # uint8 class ids
PNG = b"\x89PNG\r\n\x1a\n"

File = tuple[ZipFile, str, str, str]            # an open zip, its url, the XML member, its image member
Roi = tuple[str, str | None, str, list[tuple[float, float]]]    # kind, class (None: no cytomine.terms), <name>, (x, y)s
Span = tuple[int, int, int | slice]             # first index, one past the last, the index within that run


def _span(index: int | slice, n: int) -> Span:
    """An index into an axis of length n as the run [lo, hi) it reaches and the index within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]                 # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _png_size(f: File) -> tuple[int, int]:
    """(height, width) from the header of the image of `f`; no pixel is decoded."""
    with f[0].open(f[3]) as fh:
        head = fh.read(24)
    if head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{f[1]}::{f[3]} is not a PNG (starts {head[:8]!r}); this snippet takes the grid of an "
                         "Icy XML file from the PNG image beside it")
    return int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")


def _number(node: ElementTree.Element | None, tag: str, where: str) -> float:
    text = node.findtext(tag) if node is not None else None
    try:
        value = float(text) if text is not None else float("nan")
    except ValueError:
        value = float("nan")
    if not np.isfinite(value):
        raise ValueError(f"{where}: <{tag}> is {text!r}, not a number")
    return value


def _parse(data: bytes, where: str) -> tuple[tuple[float, float] | None, list[Roi]]:
    """One Icy XML file: its (pixelSizeX, pixelSizeY) in micrometres when it states both, and its ROIs in file
    order. The vertices of a point ROI are its one position, those of a polygon ROI its points; an ROI of
    another kind has none."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{where}: XML with a DOCTYPE or an entity declaration is refused; an Icy file has none")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as e:
        raise ValueError(f"{where} is not well-formed XML ({e}); params.glob must match the Icy XML files, not "
                         "the images") from None
    meta, rois = root.find("meta"), root.find("rois")
    if root.tag != "root" or (meta is None and rois is None):
        raise ValueError(f"{where} is not an Icy XML file: its root element is <{root.tag[:40]}>"
                         f"{'' if root.tag != 'root' else ' without <meta> and <rois>'}, an Icy file is <root> "
                         "with <meta> and <rois>")
    size = None
    if meta is not None and meta.find("pixelSizeX") is not None and meta.find("pixelSizeY") is not None:
        size = (_number(meta, "pixelSizeX", where), _number(meta, "pixelSizeY", where))
    found: list[Roi] = []
    for number, roi in enumerate(rois.findall("roi") if rois is not None else [], 1):
        at = f"{where} roi {number}"
        kind = (roi.findtext("classname") or "").strip().rpartition(".")[2]
        if not kind:
            raise ValueError(f"{at}: no <classname>, which says what kind of ROI it is")
        term = (roi.findtext(f"properties/{TERMS}") or "").strip()
        if kind == POINT:
            position = roi.find("position")
            xy = [(_number(position, "pos_x", at), _number(position, "pos_y", at))]
        elif kind == POLYGON:
            xy = [(_number(p, "pos_x", at), _number(p, "pos_y", at)) for p in roi.findall("points/point")]
        else:
            xy = []
        found.append((kind, term or None, (roi.findtext("name") or "").strip(), xy))
    return size, found


def _fill(v: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows [y0, y1) and columns [x0, x1) whose centre lies inside the polygon with vertices `v`
    ((n, 2) as x, y), by the even-odd rule: pixel (r, c) has its centre at (c + 0.5, r + 0.5)."""
    p, q = v, np.roll(v, -1, axis=0)
    rows = np.arange(y0, y1) + 0.5
    low, high = np.minimum(p[:, 1], q[:, 1]), np.maximum(p[:, 1], q[:, 1])
    near = (low <= rows[-1]) & (high > rows[0])     # the edges that cross a row of the region
    p, q, low, high = p[near], q[near], low[near], high[near]
    edge, row = np.nonzero((low[:, None] <= rows) & (rows < high[:, None]))     # an edge crosses the rows it spans,
    #                                                 its lower end included and its upper not: a vertex counts once
    at = p[edge, 0] + (rows[row] - p[edge, 1]) * (q[edge, 0] - p[edge, 0]) / (q[edge, 1] - p[edge, 1])
    # a crossing at x turns inside to outside for every pixel centre at or right of it: c + 0.5 >= x
    first = np.clip(np.ceil(at - 0.5), x0, x1).astype(np.int64) - x0
    width = x1 - x0 + 1
    turns = np.bincount(row * width + first, minlength=(y1 - y0) * width).reshape(y1 - y0, width)
    return (np.cumsum(turns, axis=1)[:, :-1] & 1).astype(bool)


class _Planes:
    """One plane per XML file along z, uint8 class ids on the grid of the first file's image."""

    def __init__(self, files: list[File], yx: tuple[int, int], voxel: dict[str, float] | None, radius: int,
                 points: list[np.ndarray] | None, polygons: list[list[tuple[int, np.ndarray]]] | None):
        self._files, self._yx, self._radius = files, yx, radius
        self._points, self._polygons = points, polygons     # per plane; one of the two, as params.rois says
        self._sized = {0}                   # the planes whose image is known to have the grid's size
        self.axes = "zyx"
        self.shape = (len(files), *yx)
        self.dtype = np.dtype("uint8")
        self.voxel_size_nm = voxel
        self.access = "plane"               # one file per plane, and a region costs no more than its plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n = len(self._files)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(range(n)[z], region)       # IndexError when out of range, like numpy
        planes = [self._cut(k, region) for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        index = tuple(region.get(a, slice(None)) for a in "yx")     # an empty z range, as numpy
        return np.empty((0, *np.empty(self._yx, self.dtype)[index].shape), self.dtype)

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region's rows and columns of plane k: only the ROIs that reach into them are drawn."""
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out[ly, lx]
        if k not in self._sized:    # the grid is the first image's: an image of another size has no plane in it
            got, f, first = _png_size(self._files[k]), self._files[k], self._files[0]
            if got != self._yx:
                raise ValueError(f"{f[1]}::{f[3]} is {got[1]} wide and {got[0]} high, the first image ({first[3]}) "
                                 f"{self._yx[1]} wide and {self._yx[0]} high: all images of one array must have "
                                 "one size; narrow params.glob to the files of one size")
            self._sized.add(k)
        if self._polygons is not None:
            for value, v in self._polygons[k]:      # the larger first, so that a smaller one is drawn over it
                if v[:, 1].max() > y0 + 0.5 and v[:, 1].min() <= y1 - 0.5 and v[:, 0].min() <= x1 - 0.5:
                    out[_fill(v, y0, y1, x0, x1)] = value
        if self._points is not None:
            r = self._radius
            nearest = np.full(out.shape, r * r + 1, np.int64)   # squared distance to the nearest point so far
            for py, px, value in self._points[k].tolist():
                a0, a1, b0, b1 = max(py - r, y0), min(py + r + 1, y1), max(px - r, x0), min(px + r + 1, x1)
                if a0 < a1 and b0 < b1:
                    # distances between pixel centres are whole numbers: the disc is the same in every region
                    d2 = (np.arange(a0, a1)[:, None] - py) ** 2 + (np.arange(b0, b1)[None, :] - px) ** 2
                    best = nearest[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
                    closer = d2 < best      # within the radius, and nearer than every earlier point
                    best[closer] = d2[closer]
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][closer] = value
        return out[ly, lx]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _names(value: object) -> bool:
    return (isinstance(value, list) and len(set(map(str, value))) == len(value)
            and all(isinstance(v, str) and v for v in value))


def _top(counts: Counter) -> str:
    """A count per name, the most frequent first, cut at 60 names."""
    return f"{dict(counts.most_common(60))}{' ...' if len(counts) > 60 else ''}"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, rois, classes, skip = p.get("glob"), p.get("rois"), p.get("classes"), p.get("skip") or []
    radius, outside, unclassed = p.get("radius", 0), p.get("outside"), p.get("unclassed")
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a pattern over the XML members such as 'Data/*.xml', got {glob!r}")
    if not isinstance(radius, int) or isinstance(radius, bool) or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if outside is not None and outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {list(OUTSIDE)}, got {outside!r}")
    if unclassed is not None and unclassed not in UNCLASSED:
        raise ValueError(f"params.unclassed must be one of {list(UNCLASSED)}, got {unclassed!r}")
    if rois == "polygons" and ("radius" in p or "outside" in p):
        raise ValueError("params.radius and params.outside say how point ROIs are drawn (rois 'points'); drop "
                         "them with rois 'polygons', whose polygons are cut at the image's edge")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the files (at most one '::'); the pattern "
                             "for the XML files inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls or len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) must name at least one zip, each once")
    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io)
        members = set(z.namelist())
        names = sorted(n for n in members if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches {glob!r}")
        pairs: list[File] = []
        for name in names:
            stem = name[:-4] if name.lower().endswith(".xml") else name
            image = next((m for m in (f"{stem}.png", f"{stem}.PNG") if m in members), None)
            if image is None:
                beside = sorted(m for m in members if m.startswith(f"{stem}.") and m != name)
                raise ValueError(f"{url}::{name} has no image {stem}.png beside it (members of that name: "
                                 f"{beside[:5]}). This snippet draws an Icy XML file on the grid of the PNG image "
                                 "of its name; params.glob must match the XML files of such images only")
            pairs.append((z, url, name, image))
        files += sorted(pairs, key=lambda f: f[3])      # the order of a reader of the images
    yx = _png_size(files[0])

    # every file is read here: the classes are known only from all of them
    parsed: list[list[Roi]] = []
    sizes: Counter[tuple[float, float] | None] = Counter()
    table: dict[str, Counter[str]] = {}                 # ROIs per kind and class name, over all files
    nameless: Counter[tuple[str, str]] = Counter()      # ROIs without cytomine.terms, per (kind, <name>)
    nameless_files: list[str] = []
    for f in files:
        size, found = _parse(f[0].read(f[2]), f"{f[1]}::{f[2]}")    # zipfile inflates the member, checks its CRC
        sizes[size] += 1
        parsed.append(found)
        for kind, term, name, _ in found:
            if term is not None:
                table.setdefault(kind, Counter())[term] += 1
            elif kind == KINDS.get(rois, kind) or kind not in KINDS.values():
                nameless[(kind, name)] += 1
                nameless_files += [f[2]] if f[2] not in nameless_files else []
    offers = (f"The {len(files)} files hold, as ROI kind: {{{TERMS} name: number of ROIs}}, "
              + "; ".join(f"{kind}: {_top(table[kind])}" for kind in sorted(table))
              + (f"; and ROIs without {TERMS}, as (kind, <name>): number, {_top(nameless)}" if nameless else ""))
    if rois not in KINDS:
        raise ValueError(f"params.rois must be one of {list(KINDS)}, got {rois!r}: 'points' draws the {POINT} ROIs "
                         f"(a pixel each, or a disc of params.radius), 'polygons' fills the {POLYGON} ROIs. "
                         + offers)
    kind_drawn = KINDS[rois]
    if (not _names(classes) or not classes or not _names(skip) or set(skip) & set(classes)
            or len(classes) > MAX_CLASSES):
        raise ValueError(f"params.classes must list the {TERMS} names of the {kind_drawn} ROIs to draw, in the "
                         "order of their ids (the first is 1), and params.skip those to leave out (distinct names, "
                         f"as the files spell them, none in both, at most {MAX_CLASSES} classes), got {classes!r} "
                         f"and {skip!r}. " + offers)
    if nameless and unclassed is None:
        raise ValueError(f"{sum(nameless.values())} ROIs in {len(nameless_files)} of the {len(files)} files have no "
                         f"{TERMS} property, first in {nameless_files[0]}; as (kind, <name>): number, they are "
                         f"{_top(nameless)}. params.unclassed must say what becomes of them: 'skip' leaves them "
                         "out, 'name' takes the ROI's <name> as its class (which must then be in params.classes "
                         "or params.skip)")
    ids = {name: i for i, name in enumerate(classes, 1)}
    unknown: Counter[str] = Counter()
    undrawable: Counter[tuple[str, str]] = Counter()
    beyond: list[tuple[float, str]] = []    # a drawn point outside the image: how far, and where
    points: list[np.ndarray] = []
    polygons: list[list[tuple[int, np.ndarray]]] = []
    for f, found in zip(files, parsed):
        marks: list[tuple[int, int, int]] = []
        shapes: list[tuple[float, int, np.ndarray]] = []
        for kind, term, name, xy in found:
            if kind != kind_drawn and kind in KINDS.values():
                continue                    # the kind that the other value of params.rois draws
            if term is None:
                if unclassed == "skip":
                    continue
                term = name
            if term in skip:
                continue
            if term not in ids:
                unknown[term] += 1
            elif kind != kind_drawn:
                undrawable[(kind, term)] += 1
            elif kind == POINT:
                x, y = xy[0]
                row, col = int(np.floor(y)), int(np.floor(x))   # the pixel the point lies in
                if not (0 <= row < yx[0] and 0 <= col < yx[1]):
                    beyond.append((max(-x, x - yx[1], -y, y - yx[0]), f"{f[2]} ({term} at x {x:g}, y {y:g})"))
                    if outside == "drop":
                        continue
                    row, col = min(max(row, 0), yx[0] - 1), min(max(col, 0), yx[1] - 1)
                marks.append((row, col, ids[term]))
            elif len(xy) >= 3:              # a polygon of fewer points has no area
                v = np.array(xy, np.float64)
                area = abs(float(np.dot(v[:, 0], np.roll(v[:, 1], -1)) - np.dot(v[:, 1], np.roll(v[:, 0], -1)))) / 2
                shapes.append((area, ids[term], v))
        points.append(np.array(marks, np.int64).reshape(-1, 3))
        # the larger polygon first (the earlier of two equal), so that a smaller one is drawn over it
        polygons.append([(value, v) for _, value, v in sorted(shapes, key=lambda s: -s[0])])
    if unknown:
        raise ValueError(f"the files hold {kind_drawn} ROIs (or ROIs of a kind that is not drawn) of classes that "
                         f"are in neither params.classes {classes} nor params.skip {skip}: {_top(unknown)}. "
                         "Every class of that kind must be in one of the two, so that none is left out unseen. "
                         + offers)
    if undrawable:
        raise ValueError(f"params.classes names classes that have ROIs of a kind this snippet does not draw, as "
                         f"(kind, class): number, {_top(undrawable)}. It draws {POINT} and {POLYGON} ROIs only; "
                         "list such a class in params.skip. " + offers)
    if beyond and outside is None:
        beyond.sort(reverse=True)
        raise ValueError(f"{len(beyond)} points of the classes drawn lie outside their image's pixels ({yx[1]} "
                         f"wide, {yx[0]} high; a point is in the image when 0 <= x < width and 0 <= y < height). "
                         f"The farthest is {beyond[0][0]:g} pixels beyond the edge (0: exactly on the right or the "
                         f"bottom edge, x = width or y = height), e.g. {[where for _, where in beyond[:3]]}. "
                         "params.outside must say what becomes of them: 'drop' leaves them out, 'nearest' marks "
                         "the nearest pixel of the image (the last column for a point on the right edge)")
    voxel = None        # one size for the array: only when every file states the same
    if len(sizes) == 1 and None not in sizes:
        (px, py), = sizes
        if px > 0 and py > 0:
            voxel = {"y": py * 1000.0, "x": px * 1000.0}    # Icy states micrometres
    return _Planes(files, yx, voxel, radius, points if kind_drawn == POINT else None,
                   polygons if kind_drawn == POLYGON else None)
