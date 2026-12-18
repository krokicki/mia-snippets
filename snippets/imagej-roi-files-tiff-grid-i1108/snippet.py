"""Loose ImageJ .roi files (one outline per file, as File > Save As > Selection writes them) filled onto the yx
pixel grid of the TIFF they were drawn on, as instance ids (yx).

urls: one or more .roi files and their TIFF, each a plain URL or a zip member. The TIFF gives the grid (y and x
size, voxel size) and none of its pixels are read. No ImageJ ROI library is on the harness allowlist, so the .roi
files are parsed here: the 64-byte big-endian header and the coordinate block after it. An outline is filled as
ImageJ fills it: a polygon saved with the spline-fit option is the spline through its vertices, as ImageJ fits it
again on opening the file, and a pixel belongs to an outline that encloses its centre. See README.md."""
import struct

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imagej-roi-files-tiff-grid-i1108"
ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
OUTLINES = (0, 7, 8)            # the types stored as one closed list of vertices
SPLINE_FIT = 1                  # header option bit: the outline is the spline through the stored vertices
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
EXTEND = 7                      # vertices ImageJ's spline repeats before and after a closed outline
PLANE_AXES = "YXSC"             # tifffile's letters for the axes a TIFF may have beside one plane's y and x
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


def _name(url: str) -> str:
    """The file a url names, without its folders: of `<zip>::<member>` the member, of a plain url its path."""
    path = url.rsplit("::", 1)[1] if "::" in url else url.split("?", 1)[0].split("#", 1)[0]
    return path.rstrip("/").rsplit("/", 1)[-1]


def _second_derivatives(t: np.ndarray, v: np.ndarray) -> np.ndarray:
    """The second derivatives, at the nodes t, of the natural cubic spline through the values v."""
    n = len(t)
    y2, u = np.zeros(n), np.zeros(n)
    for i in range(1, n - 1):
        sig = (t[i] - t[i - 1]) / (t[i + 1] - t[i - 1])
        p = sig * y2[i - 1] + 2.0
        y2[i] = (sig - 1.0) / p
        d = (v[i + 1] - v[i]) / (t[i + 1] - t[i]) - (v[i] - v[i - 1]) / (t[i] - t[i - 1])
        u[i] = (6.0 * d / (t[i + 1] - t[i - 1]) - sig * u[i - 1]) / p
    for k in range(n - 2, -1, -1):
        y2[k] = y2[k] * y2[k + 1] + u[k]
    return y2


def _spline(xs: np.ndarray, ys: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The closed spline ImageJ fits through the vertices of a polygon (PolygonRoi.fitSpline), as the vertices of
    the polygon it then fills: a cubic spline of x and of y over the summed square roots of the edge lengths, the
    outline continued by EXTEND vertices at both ends, evaluated at one point for every two pixels of the
    polygon's perimeter (at least 100). ImageJ keeps vertices and node positions as 32-bit floats, and so does
    this, to round as it does."""
    n = len(xs)
    x0, y0 = np.floor(xs.min()), np.floor(ys.min())        # ImageJ fits relative to the outline's corner
    xc = np.append(xs, xs[:1]).astype("f4") - np.float32(x0)                    # closed: the first vertex again
    yc = np.append(ys, ys[:1]).astype("f4") - np.float32(y0)
    dx, dy = np.diff(xc), np.diff(yc)
    perimeter = float(np.sqrt(dx.astype("f8") ** 2 + dy.astype("f8") ** 2).sum())
    step = np.maximum(np.sqrt(np.sqrt((dx * dx + dy * dy).astype("f8"))).astype("f4"), np.float32(0.001))
    t = np.append(np.float32(0), np.cumsum(step, dtype="f4"))                   # node positions, n + 1 of them
    k = np.arange(-EXTEND, n + 1 + EXTEND)
    nodes = (t[k % n] + (np.floor_divide(k, n) * t[-1]).astype("f4")).astype("f8")
    nodes[EXTEND:EXTEND + n + 1] = t
    if not (np.diff(nodes) > 0).all():
        raise ValueError(f"an outline of {n} vertices is too long to spline: two of its nodes coincide")
    points = max(int(perimeter / 2.0), 100)
    at = np.arange(points) * (float(t[-1]) / (points - 1))
    lo = np.clip(np.searchsorted(t, at, side="right") - 1, 0, n - 1)
    h = (t[lo + 1] - t[lo]).astype("f8")
    a, b = (t[lo + 1] - at) / h, (at - t[lo]) / h
    out = []
    for v, corner in ((xc, x0), (yc, y0)):
        y2 = _second_derivatives(nodes, v[k % n].astype("f8"))[EXTEND:]
        s = a * v[lo] + b * v[lo + 1] + ((a ** 3 - a) * y2[lo] + (b ** 3 - b) * y2[lo + 1]) * (h * h) / 6.0
        out.append(s.astype("f4").astype("f8") + corner)
    return out[0], out[1]


def _outline(b: bytes, name: str) -> tuple[np.ndarray, np.ndarray]:
    """The polygon (xs, ys), in image coordinates, that ImageJ fills for one .roi holding a polygon, freehand or
    traced outline: its vertices, or of a spline-fit polygon the points of the spline through them."""
    if len(b) < 64 or b[:4] != b"Iout":
        raise ValueError(f"{name}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, _, _, n = struct.unpack_from(">hhhhH", b, 8)
    subtype, options = struct.unpack_from(">hh", b, 48)
    has = (f"ROI type {ROI_TYPES.get(kind, kind)}, subtype {subtype}, options {options}, {n} points, version "
           f"{version}")
    if kind not in OUTLINES or subtype != 0:
        raise ValueError(f"{name}: {has} is not read; {NAME} reads plain polygon, freehand and traced outlines "
                         "(types 0, 7 and 8, subtype 0)")
    spline = bool(options & SPLINE_FIT) and version >= 218
    if spline and kind != 0:
        raise ValueError(f"{name}: {has}: the spline-fit option is read on a polygon only")
    if n < 3:
        raise ValueError(f"{name}: {has}: an outline of {n} points has no interior")
    floats = bool(options & SUB_PIXEL) and version >= 222
    if len(b) < 64 + (12 if floats else 4) * n:
        raise ValueError(f"{name}: {has}: {len(b)} bytes are too few for {n} points"
                         + (" with sub-pixel coordinates" if floats else ""))
    if floats:                                                  # n int16 x, n int16 y, then n float x, n float y
        xy = np.frombuffer(b, ">f4", 2 * n, 64 + 4 * n).astype("f4")
        if not np.isfinite(xy).all():
            raise ValueError(f"{name}: {has}: a sub-pixel coordinate is not a finite number")
        xs, ys = xy[:n], xy[n:]
    else:                                                       # int16 offsets from the bounding box corner
        xy = np.frombuffer(b, ">i2", 2 * n, 64)
        if xy.min() < 0:
            raise ValueError(f"{name}: {has}: a vertex lies {-int(xy.min())} pixels left of or above the ROI's own "
                             "bounding box, which no outline ImageJ writes does")
        xs, ys = (xy[:n] + np.int32(left)).astype("f4"), (xy[n:] + np.int32(top)).astype("f4")
    if spline:
        return _spline(xs, ys)
    return xs.astype("f8"), ys.astype("f8")


def _inside(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """The pixels of rows [y0, y1) and columns [x0, x1) that ImageJ's PolygonFiller fills for the closed polygon
    (xs, ys), as a boolean (y1 - y0, x1 - x0).

    An integer coordinate is a pixel corner. An edge crosses the rows whose centres lie between its ends (each end
    rounded to a row), at the x the edge has at the row's centre; a pixel is inside when an odd number of crossings
    lie at or left of its centre (even-odd rule). Only the rows asked for are crossed."""
    xb, yb = np.roll(xs, -1), np.roll(ys, -1)
    lo = np.clip(np.floor(np.minimum(ys, yb) + 0.5).astype(np.int64), y0, y1)
    count = np.clip(np.floor(np.maximum(ys, yb) + 0.5).astype(np.int64), y0, y1) - lo
    edge = np.repeat(np.arange(len(xs)), count)
    flips = np.zeros((y1 - y0, x1 - x0 + 1), bool)          # a crossing right of the last column: the extra one
    if edge.size:
        rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
        cross = xs[edge] + (rows + 0.5 - ys[edge]) * (xb[edge] - xs[edge]) / (yb[edge] - ys[edge])
        first = np.clip(np.floor(cross + 0.5 + 1e-8), x0, x1).astype(np.int64)      # the first pixel right of it
        np.logical_xor.at(flips, (rows - y0, first - x0), True)
    return np.logical_xor.accumulate(flips, axis=1)[:, :-1]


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


class _Rois:
    """Pixel (y, x) holds the 1-based position, among the .roi urls, of the ROI that covers it; 0 where none
    does."""

    def __init__(self, outlines: list[tuple[np.ndarray, np.ndarray]], shape: tuple[int, int],
                 voxel_size_nm: dict[str, float] | None):
        self._outlines = outlines
        # the rows and columns an outline can reach: [top, bottom) and [left, right)
        self._boxes = [(int(np.floor(ys.min())), int(np.ceil(ys.max())) + 1,
                        int(np.floor(xs.min())), int(np.ceil(xs.max())) + 1) for xs, ys in outlines]
        self.axes, self.shape = "yx", shape
        self.dtype = np.dtype("uint16" if len(outlines) <= 65535 else "uint32")
        self.voxel_size_nm = voxel_size_nm
        self.access = "plane"           # nothing is fetched by a read; a box costs the outlines that cross it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        # in url order: where two ROIs overlap, the later one is kept
        for i, ((xs, ys), (top, bottom, left, right)) in enumerate(zip(self._outlines, self._boxes), 1):
            a0, a1, b0, b1 = max(y0, top), min(y1, bottom), max(x0, left), min(x1, right)
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = i
        return np.array(out[yi][..., xi])


def _grid(io: IO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """The (y, x) size of the one plane of a TIFF's first series and its y/x voxel size (OME PhysicalSize, or
    ImageJ unit with X/YResolution; None when the file doesn't say). Header only when the file can be read by
    range."""
    try:
        fh = io.open(url)
    except NeedsFetch:          # deflated member, or a server without Range: stage the whole file
        fh = open(io.fetch(url), "rb")
    with fh:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{_name(url)}: not a TIFF ({e}); urls must name .roi files and the one TIFF they "
                             "were drawn on") from e
        with tif:
            s = tif.series[0]
            sizes = ", ".join(f"{a}={n}" for a, n in zip(s.axes, s.shape))
            if s.axes.count("Y") != 1 or s.axes.count("X") != 1:
                raise ValueError(f"{_name(url)}: tifffile axes {sizes} have no single Y and X")
            if any(a not in PLANE_AXES and n > 1 for a, n in zip(s.axes, s.shape)):
                raise ValueError(f"{_name(url)}: tifffile axes {sizes}: the TIFF is a stack of planes. {NAME} "
                                 "fills .roi files onto one yx plane and has no param to place them in a stack")
            shape = (int(s.shape[s.axes.index("Y")]), int(s.shape[s.axes.index("X")]))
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
                    if num:
                        out[a] = den / num * scale
    return shape, out or None


def open_array(src: Source, io: IO) -> Array:
    urls = [u for url in src.urls for u in io.expand(url)]
    rois = [u for u in urls if _name(u).lower().endswith(".roi")]
    rest = [u for u in urls if not _name(u).lower().endswith(".roi")]
    if not rois or len(rest) != 1:
        raise ValueError("urls must name one or more ImageJ .roi files (names ending in .roi) and the one TIFF they "
                         f"were drawn on, got {len(rois)} .roi and {len(rest)} other: "
                         f"{[_name(u) for u in rest[:8]]}")
    shape, voxel_size_nm = _grid(io, rest[0])
    outlines = []
    for i, url in enumerate(rois, 1):           # a .roi is a few kB: staged whole, and read here to know its type
        xs, ys = _outline(io.fetch(url).read_bytes(), _name(url))
        if xs.max() < 0 or ys.max() < 0 or xs.min() >= shape[1] or ys.min() >= shape[0]:
            raise ValueError(f"{_name(url)} (ROI {i} of {len(rois)}) spans x {xs.min():g}..{xs.max():g}, y "
                             f"{ys.min():g}..{ys.max():g}, outside the {shape[0]} x {shape[1]} (y, x) grid of "
                             f"{_name(rest[0])}; is this the image the ROI was drawn on?")
        outlines.append((xs, ys))
    return _Rois(outlines, shape, voxel_size_nm)
