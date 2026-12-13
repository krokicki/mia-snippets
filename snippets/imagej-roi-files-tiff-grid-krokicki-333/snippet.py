"""Loose ImageJ .roi files (one outline per file, as File > Save As > Selection writes it) filled onto the yx
pixel grid of the single-page grey TIFF each was drawn on, as instance ids; and those TIFFs themselves.

urls: TIFF files and .roi files, each a plain URL or a zip member. Without a .roi the array is the TIFFs' pixels;
with .roi files it is the label on the same grid. One TIFF is a yx array and takes every .roi given; several
TIFFs are the z planes of one zyx array, in the order of their file names, and each takes the .roi of its own
name (<stem>.tif with <stem>.roi). No ImageJ ROI library is on the harness allowlist, so the .roi files are
parsed here: the 64-byte big-endian header, the coordinate block after it, and the spline that ImageJ fits
through the vertices of an outline saved with its spline-fit flag. See README.md."""
import re
import struct

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
ROI_SUBTYPES = {0: "none", 1: "text", 2: "arrow", 3: "ellipse", 4: "image", 5: "rotated rectangle"}
OUTLINES = (0, 7, 8)            # the types stored as one closed list of vertices
SPLINE_FIT = 1                  # header option bit: the vertices are the nodes of a spline, fitted when opened
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "mm": 1e6}                         # ImageJ's escaped form
TIFF_NAMES, ROI_NAMES = (".tif", ".tiff"), (".roi",)
DIGITS = re.compile(r"(\d+)")
SHOWN = 12                      # names listed in an error before it says how many more there are


def _name(url: str) -> str:
    """The file name a url ends in: of the member of `<zip>::<member>`, else of the url without query or
    fragment."""
    path = url.rsplit("::", 1)[1] if "::" in url else url.split("?", 1)[0].split("#", 1)[0]
    return path.rsplit("/", 1)[-1]


def _stem(url: str) -> str:
    """The file name without its extension: what pairs B310-CondCO-day18-a.roi with B310-CondCO-day18-a.tif."""
    return _name(url).rsplit(".", 1)[0]


def _natural(url: str) -> tuple[list[tuple[int, str]], str]:
    """Sort key on the file name with its digit runs compared as numbers (cell2 before cell10), then the url."""
    return [(int(p), "") if p.isdigit() else (-1, p) for p in DIGITS.split(_name(url))], url


def _listed(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(names[:SHOWN]) + more


def _spline(xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The closed curve ImageJ makes of the nodes of a spline-fit outline (PolygonRoi.fitSpline): a periodic
    cubic spline through the nodes, its parameter growing by the square root of the distance from node to node,
    evaluated at one point per two pixels of the node polygon's perimeter (at least 100)."""
    n = len(xs)
    step_x, step_y = np.roll(xs, -1) - xs, np.roll(ys, -1) - ys         # node i to node i + 1, the last to the first
    length = float(np.hypot(step_x, step_y).sum())
    h = np.maximum(np.sqrt(np.hypot(step_x, step_y)), 0.001)             # as ImageJ: no zero step at a doubled node
    t = np.concatenate([[0.0], np.cumsum(h)])
    # second derivatives m at the nodes: h[i-1] m[i-1] + 2 (h[i-1] + h[i]) m[i] + h[i] m[i+1] = rhs[i], indices
    # modulo n. A cyclic tridiagonal system: solved as a tridiagonal one plus a rank-one correction
    # (Sherman-Morrison), for both coordinates at once
    below, above = np.roll(h, 1), h
    diag = 2.0 * (below + above)
    rhs = np.stack([6.0 * ((np.roll(v, -1) - v) / above - (v - np.roll(v, 1)) / below) for v in (xs, ys)], 1)
    gamma = -diag[0]
    diag = diag.copy()
    diag[0] -= gamma
    diag[-1] -= above[-1] * below[0] / gamma
    u = np.zeros(n)
    u[0], u[-1] = gamma, above[-1]
    work = np.concatenate([rhs, u[:, None]], 1)                         # three right-hand sides
    d = diag.copy()
    for i in range(1, n):                                               # elimination
        w = below[i] / d[i - 1]
        d[i] -= w * above[i - 1]
        work[i] -= w * work[i - 1]
    work[-1] /= d[-1]
    for i in range(n - 2, -1, -1):                                      # back substitution
        work[i] = (work[i] - above[i] * work[i + 1]) / d[i]
    y, z = work[:, :2], work[:, 2]
    m = y - np.outer(z, (y[0] + below[0] * y[-1] / gamma) / (1.0 + z[0] + below[0] * z[-1] / gamma))
    points = max(int(length / 2.0), 100)
    at = np.arange(points) * (t[-1] / (points - 1))                     # the last point is the first again
    k = np.clip(np.searchsorted(t, at, side="right") - 1, 0, n - 1)     # the interval each point lies in
    a, b = (t[k + 1] - at) / h[k], (at - t[k]) / h[k]
    out = []
    for j, v in enumerate((xs, ys)):
        v1, m0, m1 = np.roll(v, -1)[k], m[k, j], np.roll(m[:, j], -1)[k]
        out.append(a * v[k] + b * v1 + ((a ** 3 - a) * m0 + (b ** 3 - b) * m1) * h[k] ** 2 / 6.0)
    return out[0], out[1]


def _outline(b: bytes, name: str) -> tuple[np.ndarray, np.ndarray]:
    """The closed outline (xs, ys) of one .roi in image coordinates, where an integer is a pixel corner: the
    vertices of a polygon, freehand or traced ROI (the fitted curve when the file says spline-fit), or the four
    corners of a rectangle."""
    if len(b) < 64 or b[:4] != b"Iout":
        raise ValueError(f"{name}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, bottom, right, n = struct.unpack_from(">hhhhH", b, 8)
    (composite,) = struct.unpack_from(">i", b, 36)
    subtype, options = struct.unpack_from(">hh", b, 48)
    (arc,) = struct.unpack_from(">h", b, 54)
    floats = bool(options & SUB_PIXEL) and version >= 222
    what = ROI_TYPES.get(kind, f"type {kind}")
    if kind == 1 and not composite and not arc and subtype == 0:
        x0, y0, x1, y1 = float(left), float(top), float(right), float(bottom)
        if floats and version >= 223:                           # a sub-pixel rectangle: x, y, width, height
            x0, y0, w, h = struct.unpack_from(">ffff", b, 18)
            x1, y1 = x0 + w, y0 + h
        if not (x1 > x0 and y1 > y0):
            raise ValueError(f"{name}: a rectangle of x {x0:g}..{x1:g}, y {y0:g}..{y1:g} has no interior")
        return np.array([x0, x1, x1, x0]), np.array([y0, y0, y1, y1])
    if kind not in OUTLINES or subtype != 0:
        if kind == 1 and composite:
            what = "composite (a shape of several outlines)"
        elif kind == 1 and arc:
            what = "rounded rectangle"
        raise ValueError(f"{name}: ROI type {what} (subtype {ROI_SUBTYPES.get(subtype, subtype)}) is not read; "
                         "only polygon, freehand and traced outlines without a subtype, and plain rectangles, are")
    if n == 0:                                                  # more points than the 16-bit count holds
        (n,) = struct.unpack_from(">i", b, 18)
    if n < 3:
        raise ValueError(f"{name}: a {what} outline of {n} points has no interior")
    if len(b) < 64 + (12 if floats else 4) * n:
        raise ValueError(f"{name}: {len(b)} bytes are too few for {n} points"
                         + (" with sub-pixel coordinates" if floats else ""))
    if floats:                                                  # n int16 x, n int16 y, then n float x, n float y
        xy = np.frombuffer(b, ">f4", 2 * n, 64 + 4 * n).astype("f8")
        xs, ys = xy[:n], xy[n:]
    else:                               # int16 offsets from the bounding box corner; ImageJ reads a negative as 0
        xy = np.maximum(np.frombuffer(b, ">i2", 2 * n, 64), 0).astype("f8")
        xs, ys = xy[:n] + left, xy[n:] + top
    if not (np.isfinite(xs).all() and np.isfinite(ys).all()):
        raise ValueError(f"{name}: the outline has coordinates that are not finite numbers")
    if options & SPLINE_FIT and version >= 218:
        xs, ys = _spline(xs, ys)
    return xs, ys


def _inside(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows y0..y1-1 and columns x0..x1-1 whose centres the closed outline encloses (even-odd
    rule), as a mask of that window. Only the edges that cross the window's rows are looked at."""
    mask = np.zeros((y1 - y0, x1 - x0), bool)
    xa, ya, xb, yb = xs, ys, np.roll(xs, -1), np.roll(ys, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb)
    lo = np.maximum(np.ceil(np.minimum(ya, yb) - 0.5), y0).astype(np.int64)
    hi = np.minimum(np.ceil(np.maximum(ya, yb) - 0.5), y1).astype(np.int64)
    count = np.maximum(hi - lo, 0)
    edge = np.repeat(np.arange(len(xs)), count)
    if not edge.size:
        return mask
    rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
    cross = xa[edge] + (xb[edge] - xa[edge]) * (rows + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
    # the pixels of that row whose centres lie left of the crossing are columns 0..col-1 of the window; a pixel
    # is inside when an odd number of crossings lie right of its centre
    col = (np.clip(np.ceil(cross - 0.5), x0, x1) - x0).astype(np.int64)
    flips = np.zeros((mask.shape[0], mask.shape[1] + 1), np.int32)
    np.add.at(flips, (rows - y0, col), 1)
    right = np.cumsum(flips[:, ::-1], axis=1)[:, ::-1]          # crossings at this column or beyond
    return (right[:, 1:] & 1).astype(bool)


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


def _tiff(io: IO, url: str) -> tifffile.TiffFile:
    try:
        return tifffile.TiffFile(io.open(url))
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return tifffile.TiffFile(io.fetch(url))


def _voxel_size_nm(tif: tifffile.TiffFile) -> dict[str, float] | None:
    """The y/x pixel size a TIFF states: OME PhysicalSize, or ImageJ's unit with X/YResolution (pixels per
    unit). None otherwise: the resolution tags of a plain TIFF describe a print size."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and (tif.imagej_metadata or {}).get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
    return out or None


def _grid(io: IO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """The (y, x) size of a TIFF's first series and its voxel size, from the header."""
    with _tiff(io, url) as tif:
        s = tif.series[0]
        if s.axes.count("Y") != 1 or s.axes.count("X") != 1:
            raise ValueError(f"{_name(url)}: tifffile axes {s.axes!r} {tuple(s.shape)} have no single Y and X")
        return (int(s.shape[s.axes.index("Y")]), int(s.shape[s.axes.index("X")])), _voxel_size_nm(tif)


def _same_size(a: dict[str, float] | None, b: dict[str, float] | None) -> bool:
    if a is None or b is None:
        return a is b
    return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= 1e-6 * abs(a[k]) for k in a)


class _Images:
    """Single-page grey TIFFs of one size and dtype: the one file as yx, several as the z planes of zyx."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        with _tiff(io, urls[0]) as tif:
            page = self._page(tif, 0)
            self._plane, self.dtype = (int(page.shape[0]), int(page.shape[1])), np.dtype(page.dtype)
            self.voxel_size_nm = _voxel_size_nm(tif)
            # rows by range where the pixels are stored raw in one run; else a page is decoded whole
            self.access = "chunk" if self._data_offset(page) is not None else "plane"
        self.axes = "yx" if len(urls) == 1 else "zyx"
        self.shape: tuple[int, ...] = self._plane if len(urls) == 1 else (len(urls), *self._plane)

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        s = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX":
            raise ValueError(f"{_name(self._urls[k])}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(tif.pages)} "
                             f"page(s) in {len(tif.series)} series; this snippet reads single-page grey (YX) "
                             "TIFFs, one image per file")
        page = tif.pages[0]
        if k > 0:       # every plane must be what the array says it is, checked when the plane is read
            if (int(page.shape[0]), int(page.shape[1])) != self._plane or np.dtype(page.dtype) != self.dtype:
                raise ValueError(f"{_name(self._urls[k])}: {page.dtype} {tuple(page.shape)} differs from "
                                 f"{_name(self._urls[0])}'s {self.dtype} {self._plane}; the TIFFs of one array "
                                 "must agree, bind images of another size as another array")
            if not _same_size(_voxel_size_nm(tif), self.voxel_size_nm):
                raise ValueError(f"{_name(self._urls[k])}: pixel size {_voxel_size_nm(tif)} nm differs from "
                                 f"{_name(self._urls[0])}'s {self.voxel_size_nm}; bind it as another array")
        return page

    @staticmethod
    def _data_offset(page: tifffile.TiffPage) -> int | None:
        """File offset of the pixel block when it is stored raw in one run (rows can be read by range)."""
        if page.compression != 1 or page.predictor != 1 or page.fillorder != 1 or page.is_tiled:
            return None
        offsets, counts = page.dataoffsets, page.databytecounts      # strips, in row order
        size = int(np.prod(page.shape)) * np.dtype(page.dtype).itemsize
        if not offsets or len(offsets) != len(counts) or sum(counts) != size:
            return None
        if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
            return None
        return int(offsets[0])

    def _rows(self, k: int, y0: int, y1: int) -> np.ndarray:
        """Rows y0..y1-1 of plane k, all columns."""
        ny, nx = self._plane
        with _tiff(self._io, self._urls[k]) as tif:
            page = self._page(tif, k)
            offset = self._data_offset(page)
            if offset is None:
                return np.asarray(page.asarray())[y0:y1]
            stored = np.dtype(page.dtype).newbyteorder(tif.byteorder)
            fh = tif.filehandle
            fh.seek(offset + y0 * nx * stored.itemsize)
            buf = fh.read((y1 - y0) * nx * stored.itemsize)
        if len(buf) != (y1 - y0) * nx * stored.itemsize:
            raise ValueError(f"{_name(self._urls[k])}: the file ends inside the pixel data")
        return np.frombuffer(buf, stored).reshape(y1 - y0, nx).astype(self.dtype, copy=False)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._plane
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        z0, z1, zi = _span(region.get("z", slice(None)) if "z" in self.axes else 0, len(self._urls))
        planes = sorted({int(k) + z0 for k in np.atleast_1d(zi)}) if z1 > z0 else []
        out = np.zeros((z1 - z0, y1 - y0, x1 - x0), self.dtype)
        if out.size:
            for k in planes:
                out[k - z0] = self._rows(k, y0, y1)[:, x0:x1]
        return np.array(out[zi][..., yi, :][..., xi])


class _Rois:
    """Pixel (y, x) of plane z holds the 1-based position, among that plane's .roi files in name order, of the
    ROI whose outline encloses its centre; 0 where none does."""

    def __init__(self, io: IO, planes: list[list[str]], shape: tuple[int, int],
                 voxel_size_nm: dict[str, float] | None):
        self._io, self._planes, self._grid = io, planes, shape
        self._outlines: dict[int, list[tuple[int, np.ndarray, np.ndarray]]] = {}
        self.axes = "yx" if len(planes) == 1 else "zyx"
        self.shape: tuple[int, ...] = shape if len(planes) == 1 else (len(planes), *shape)
        self.dtype = np.dtype("uint16" if max(len(p) for p in planes) <= 65535 else "uint32")
        self.voxel_size_nm = voxel_size_nm
        self.access = "plane"           # a plane's .roi files are read whole when it is first read

    def _plane(self, k: int) -> list[tuple[int, np.ndarray, np.ndarray]]:
        """The outlines of plane k as (id, xs, ys), read from its .roi files the first time."""
        if k not in self._outlines:
            ny, nx = self._grid
            found = []
            for i, url in enumerate(self._planes[k], 1):
                try:
                    with self._io.open(url) as fh:
                        b = fh.read()
                except NeedsFetch:      # a deflated zip member, or a server without Range
                    b = self._io.fetch(url).read_bytes()
                xs, ys = _outline(b, _name(url))
                if xs.max() <= 0 or ys.max() <= 0 or xs.min() >= nx or ys.min() >= ny:
                    raise ValueError(f"{_name(url)}: the ROI spans x {xs.min():g}..{xs.max():g}, y {ys.min():g}.."
                                     f"{ys.max():g}, outside the TIFF's {ny} x {nx} (y, x) grid; is this the "
                                     "image it was drawn on?")
                found.append((i, xs, ys))
            self._outlines[k] = found
        return self._outlines[k]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self._grid
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        z0, z1, zi = _span(region.get("z", slice(None)) if "z" in self.axes else 0, len(self._planes))
        planes = sorted({int(k) + z0 for k in np.atleast_1d(zi)}) if z1 > z0 else []
        out = np.zeros((z1 - z0, y1 - y0, x1 - x0), self.dtype)
        if out.size:
            for k in planes:
                for i, xs, ys in self._plane(k):    # in name order: where two ROIs overlap, the later one is kept
                    a0, a1 = max(y0, int(np.floor(ys.min()))), min(y1, int(np.ceil(ys.max())))
                    b0, b1 = max(x0, int(np.floor(xs.min()))), min(x1, int(np.ceil(xs.max())))
                    if a0 < a1 and b0 < b1:         # only the part of the outline's box that the region holds
                        out[k - z0, a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = i
        return np.array(out[zi][..., yi, :][..., xi])


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls name the same file twice")
    tiffs = sorted((u for u in urls if _name(u).lower().endswith(TIFF_NAMES)), key=_natural)
    rois = sorted((u for u in urls if _name(u).lower().endswith(ROI_NAMES)), key=_natural)
    known = {*tiffs, *rois}
    other = [_name(u) for u in urls if u not in known]
    if other or not tiffs:
        raise ValueError(f"urls must name TIFF files ({', '.join(TIFF_NAMES)}), for a label together with ImageJ "
                         f".roi files; got {len(tiffs)} TIFF, {len(rois)} .roi"
                         + (f" and {len(other)} other: {_listed(other)}" if other else ""))
    stems = [_stem(u) for u in tiffs]
    twice = sorted({s for s in stems if stems.count(s) > 1})
    if twice:
        raise ValueError(f"several TIFFs share a file name, so their order and their .roi files cannot be told "
                         f"apart: {_listed(twice)}")
    if not rois:
        return _Images(io, tiffs)
    if len(tiffs) == 1:                 # one image: every .roi is an object on it, whatever its name
        planes = [rois]
    else:                               # a stack: plane k is the k-th TIFF by name, its ROI the .roi of that name
        by_stem: dict[str, list[str]] = {}
        for u in rois:
            by_stem.setdefault(_stem(u), []).append(u)
        bare = [_name(u) for u, s in zip(tiffs, stems) if s not in by_stem]
        stray = [_name(u) for s, us in by_stem.items() if s not in stems for u in us]
        several = [_name(u) for us in by_stem.values() if len(us) > 1 for u in us]
        if bare or stray or several:
            raise ValueError(
                f"with several TIFFs ({len(tiffs)}) each is one z plane and takes the one .roi of its own file name "
                "(<stem>.tif with <stem>.roi)"
                + (f"; TIFFs without a .roi: {_listed(bare)}" if bare else "")
                + (f"; .roi files without a TIFF: {_listed(stray)}" if stray else "")
                + (f"; .roi files of one name: {_listed(several)}" if several else "")
                + ". Leave an image without an outline out of both the raw and the label urls")
        planes = [by_stem[s] for s in stems]
    shape, voxel_size_nm = _grid(io, tiffs[0])
    return _Rois(io, planes, shape, voxel_size_nm)
