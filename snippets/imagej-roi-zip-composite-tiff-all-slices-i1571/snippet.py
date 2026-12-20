"""An ImageJ ROI zip (a RoiSet of the ROI Manager: one .roi per object) whose outlines were drawn on a 2D view of a
z stack and stand for the object through the stack: a label on the grid of the TIFF stack, zyx with the same
outline on every slice (yx for a TIFF of one plane).

urls: the ROI zip and its TIFF, each a plain URL or a zip member (the ROI zip may be a zip nested in a zip).
Composite ROIs (ImageJ's ShapeRoi: a path of move, line, curve and close segments) are filled by the even-odd rule
over all their sub-paths, as are polygon, freehand and traced outlines; rectangles are their box. A pixel holds
its ROI's 1-based position in the zip. The TIFF gives the grid (slices, y, x, voxel size) from its header: none
of its pixels are read, and of a deflated zip member only the first bytes are inflated. No ImageJ ROI library is
on the harness allowlist, so the .roi files are parsed here. See README.md."""
import struct
import zipfile
from typing import BinaryIO, NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ROI_TYPES = {0: "polygon", 1: "rectangle", 2: "oval", 3: "line", 4: "freeline", 5: "polyline", 6: "noRoi",
             7: "freehand", 8: "traced", 9: "angle", 10: "point"}
SUBTYPES = {1: "text", 2: "arrow", 3: "ellipse", 4: "image", 5: "rotated rectangle"}
OUTLINES = (0, 7, 8)            # the types stored as one closed list of vertices
RECTANGLE = 1                   # also the type byte of a composite, which is told by its shape array
READ = "composite shapes, polygon, freehand and traced outlines and rectangles"
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
HEADER, HEADER2 = 64, 16        # bytes of the header, and of the second header up to the end of the position
MOVE, LINE, QUAD, CUBIC, CLOSE = range(5)       # java.awt.geom.PathIterator's segment types
VALUES = {MOVE: 2, LINE: 2, QUAD: 4, CUBIC: 6, CLOSE: 0}    # coordinates after the type of a segment
STEPS_MAX = 512                 # line pieces a curve is flattened into, at most
HEAD = 1 << 20                  # bytes of a deflated TIFF member inflated for its header before it is staged whole
LISTED = 60                     # ROIs an error lists
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "mm": 1e6, "cm": 1e7}            # ImageJ's escaped form


class _Grid(NamedTuple):
    """What the TIFF says of the stack the ROIs were drawn on."""
    channels: int               # tifffile's C axis; RGB samples (S) do not count, ImageJ's stack positions pass them
    slices: int                 # Z (or the page axis of a plain multi-page TIFF)
    frames: int                 # T
    ny: int
    nx: int
    axes: str                   # tifffile's, for the errors
    shape: tuple[int, ...]
    voxel_size_nm: dict[str, float] | None

    def stack(self) -> str:
        return (f"tifffile axes {self.axes!r} {self.shape}: {self.channels} channel(s), {self.slices} slice(s), "
                f"{self.frames} frame(s)")


class _Roi(NamedTuple):
    """One .roi of the zip: what its header says, and its outline as edges in image coordinates."""
    number: int                 # 1-based position among the zip's .roi members
    name: str                   # the member's name without '.roi'
    kind: int
    subtype: int
    composite: bool
    rounded: bool
    box: tuple[int, int, int, int]              # top, left, bottom, right
    czt: tuple[int, int, int]                   # hyperstack position, 1-based, 0 for none
    position: int                               # stack position, 1-based, 0 for none
    paths: int                                  # sub-paths of the outline
    edges: np.ndarray                           # (n, 4): xa, ya, xb, yb of every edge, each sub-path closed

    def type_name(self) -> str:
        if self.composite:
            return f"composite of {self.paths} sub-path(s)"
        name = ROI_TYPES.get(self.kind, f"type {self.kind}")
        return f"{name} ({SUBTYPES.get(self.subtype, f'subtype {self.subtype}')})" if self.subtype else name

    def where(self) -> str:
        c, z, t = self.czt
        if c or z or t:
            return f"channel {c}, slice {z}, frame {t}"
        return f"stack position {self.position}" if self.position else "no position"

    def line(self) -> str:
        top, left, bottom, right = self.box
        return (f"{self.number}: {self.name!r} {self.type_name()}, {self.where()}, "
                f"x {left}..{right}, y {top}..{bottom}")


def _name(url: str) -> str:
    """The file a url names: the member of `<zip>::<member>`, else the url without query or fragment."""
    return url.rsplit("::", 1)[1] if "::" in url else url.split("?", 1)[0].split("#", 1)[0]


def _listing(rois: list[_Roi]) -> str:
    lines = [r.line() for r in rois[:LISTED]]
    if len(rois) > LISTED:
        lines.append(f"... and {len(rois) - LISTED} more")
    return "; ".join(lines)


# ---------------------------------------------------------------------------------------------------------------
# the .roi files


def _curve(points: np.ndarray) -> np.ndarray:
    """A quadratic (3 points) or cubic (4 points) Bezier curve as the points of a line through it, without its
    first one: as many pieces as the control polygon is long in pixels, four to a pixel."""
    length = float(np.hypot(*np.diff(points, axis=0).T).sum())
    t = np.linspace(0.0, 1.0, int(min(max(np.ceil(4 * length), 8), STEPS_MAX)) + 1)[1:, None]
    if len(points) == 3:
        p0, p1, p2 = points
        return (1 - t) ** 2 * p0 + 2 * (1 - t) * t * p1 + t ** 2 * p2
    p0, p1, p2, p3 = points
    return (1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3


def _shape(values: np.ndarray, member: str) -> tuple[int, np.ndarray]:
    """The path of a composite ROI as (sub-paths, edges). The array holds segments, each its type and its
    coordinates in the image: a move starts a sub-path, a line or a curve goes on from the point before, a close
    goes back to the sub-path's start. A sub-path left open is closed, as a fill closes it."""
    runs: list[np.ndarray] = []         # each sub-path: its points in order
    points: list[np.ndarray] = []
    k, n = 0, len(values)
    if not np.isfinite(values).all():
        raise ValueError(f"{member}: the shape array of this composite ROI holds values that are not numbers")
    while k < n:
        kind = int(values[k]) if values[k] == int(values[k]) else -1
        if kind not in VALUES or k + 1 + VALUES[kind] > n:
            raise ValueError(f"{member}: the shape array of this composite ROI has no segment type {values[k]:g} "
                             f"with its coordinates at value {k} of {n} (0 move, 1 line, 2 quadratic curve, "
                             "3 cubic curve, 4 close)")
        xy = values[k + 1:k + 1 + VALUES[kind]].reshape(-1, 2)
        k += 1 + VALUES[kind]
        if kind == MOVE or kind == CLOSE:
            start = points[0][:1] if points else None
            if points:
                runs.append(np.concatenate(points))
            points = [xy] if kind == MOVE else ([start] if start is not None else [])   # a close leaves the pen at
        elif not points:                                                                # the sub-path's start
            raise ValueError(f"{member}: the shape array of this composite ROI draws before its first move")
        elif kind == LINE:
            points.append(xy)
        else:
            points.append(_curve(np.concatenate([points[-1][-1:], xy])))
    if points:
        runs.append(np.concatenate(points))
    runs = [r for r in runs if len(r) > 1]
    if not runs:
        return 0, np.zeros((0, 4))
    return len(runs), np.concatenate([np.concatenate([r, np.roll(r, -1, axis=0)], axis=1) for r in runs])


def _roi(b: bytes, member: str, number: int) -> _Roi:
    """One .roi: the 64-byte big-endian header, the coordinates or the shape array after it and, in the second
    header, the hyperstack position."""
    name = member[:-4] if member.lower().endswith(".roi") else member
    if len(b) < HEADER or b[:4] != b"Iout":
        raise ValueError(f"{member}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, bottom, right, n = struct.unpack_from(">4hH", b, 8)
    shape_size, = struct.unpack_from(">i", b, 36)
    subtype, options = struct.unpack_from(">hH", b, 48)
    arc, position, header2 = struct.unpack_from(">hii", b, 54)
    czt = (0, 0, 0)
    if 0 < header2 and header2 + HEADER2 <= len(b):
        czt = struct.unpack_from(">3i", b, header2 + 4)
    paths, edges = 0, np.zeros((0, 4))
    if shape_size > 0:              # a composite: `shape_size` floats, the segments of its path
        if HEADER + 4 * shape_size > len(b):
            raise ValueError(f"{member}: {len(b)} bytes are too few for a shape array of {shape_size} values")
        paths, edges = _shape(np.frombuffer(b, ">f4", shape_size, HEADER).astype("f8"), member)
    elif kind in OUTLINES:
        if n == 0:                  # more than 65535 coordinates: the count is in the 4 bytes after the short
            n, = struct.unpack_from(">i", b, 18)
        floats = bool(options & SUB_PIXEL) and version >= 222
        if n < 0 or HEADER + (12 if floats else 4) * n > len(b):
            raise ValueError(f"{member}: {len(b)} bytes are too few for {n} coordinates"
                             + (" with sub-pixel values" if floats else ""))
        if floats:                  # n int16 x, n int16 y, then n float x, n float y in image coordinates
            xy = np.frombuffer(b, ">f4", 2 * n, HEADER + 4 * n).astype("f8").reshape(2, n).T
        else:                       # int16 offsets from the bounding box corner; ImageJ reads a negative one as 0
            xy = np.maximum(np.frombuffer(b, ">i2", 2 * n, HEADER), 0).astype("f8").reshape(2, n).T + (left, top)
        if n > 1:
            paths, edges = 1, np.concatenate([xy, np.roll(xy, -1, axis=0)], axis=1)
    return _Roi(number, name, kind, subtype, shape_size > 0, kind == RECTANGLE and shape_size <= 0 and arc > 0,
                (top, left, bottom, right), (int(czt[0]), int(czt[1]), int(czt[2])), position, paths, edges)


def _rois(io: IO, url: str) -> list[_Roi]:
    """Every .roi of the ROI zip, in the order of the zip's directory."""
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:          # a deflated member of an outer zip, or a server without Range
        fh = open(io.fetch(url), "rb")
    with fh:
        try:
            z = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{_name(url)}: not a zip ({e}); the url whose name ends in .zip must be the ImageJ "
                             "ROI zip") from None
        with z:
            members = [m for m in z.infolist() if not m.is_dir() and m.filename.lower().endswith(".roi")
                       and not m.filename.startswith("__MACOSX/") and not m.filename.rsplit("/", 1)[-1].startswith("._")]
            if not members:
                raise ValueError(f"{_name(url)}: the zip holds no .roi file ({len(z.infolist())} members: "
                                 f"{', '.join(repr(m.filename) for m in z.infolist()[:10])})")
            return [_roi(z.read(m), m.filename, i) for i, m in enumerate(members, 1)]


# ---------------------------------------------------------------------------------------------------------------
# the TIFF's header


class _Head:
    """A deflated zip member as a read-only file of its full size of which only the first `limit` bytes can be
    read: they are inflated as far as a read needs them. A read past them raises and sets `passed`, which also
    tells when the reader of the file took the error for the file's end."""

    def __init__(self, member: BinaryIO, size: int, limit: int):
        self._member, self._size, self._limit = member, size, min(limit, size)
        self._data = bytearray()
        self._pos = 0
        self.passed = False

    def seek(self, offset: int, whence: int = 0) -> int:
        self._pos = max(offset + (0, self._pos, self._size)[whence], 0)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def read(self, n: int | None = -1) -> bytes:
        end = self._size if n is None or n < 0 else min(self._pos + n, self._size)
        if end > self._limit:
            self.passed = True
            raise OSError(f"a read up to byte {end} passes the {self._limit} bytes inflated for the header")
        while len(self._data) < end:
            piece = self._member.read(max(end - len(self._data), 1 << 16))
            if not piece:
                break
            self._data += piece
        out = bytes(self._data[self._pos:end])
        self._pos += len(out)
        return out

    def close(self) -> None:
        self._member.close()


def _voxel_size(tif: tifffile.TiffFile, slices: int) -> dict[str, float] | None:
    """y and x, and z for a stack of slices, from OME PhysicalSize, or from ImageJ's unit with X/YResolution and
    spacing; None when the file does not say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx" if slices > 1 else "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and str(tif.imagej_metadata.get("unit", "")).strip().lower() in NM:
        scale, tags = NM[str(tif.imagej_metadata["unit"]).strip().lower()], tif.pages.first.tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num and den:
                out[a] = den / num * scale
        spacing = tif.imagej_metadata.get("spacing")
        if out and slices > 1 and isinstance(spacing, (int, float)) and spacing > 0:
            out["z"] = float(spacing) * scale
    return out or None


def _stack(axes: str, shape: tuple[int, ...], url: str, tif: tifffile.TiffFile) -> _Grid:
    """The stack that tifffile's axes of a series describe."""
    size = {"C": 1, "Z": 1, "T": 1}
    for a, n in zip(axes, shape):
        key = {"C": "C", "Z": "Z", "I": "Z", "Q": "Z", "T": "T"}.get(a)
        if a in "YXS" and axes.count(a) == 1:
            continue
        if key is None or (size[key] > 1 and n > 1):
            raise ValueError(f"{_name(url)}: tifffile axes {axes!r} {shape} are not a stack this snippet places "
                             "ROIs on: one Y and one X, and at most one each of channels (C) and slices (Z, or the "
                             "pages I/Q of a plain multi-page TIFF)")
        size[key] *= n
    if "Y" not in axes or "X" not in axes:
        raise ValueError(f"{_name(url)}: tifffile axes {axes!r} {shape} have no Y and X")
    if size["T"] > 1:
        raise ValueError(f"{_name(url)}: tifffile axes {axes!r} {shape} have {size['T']} frames. This snippet "
                         "draws an outline on every slice of a z stack; whether an outline holds for every frame "
                         "of a series it does not know, so a TIFF with a time axis is not read")
    return _Grid(size["C"], size["Z"], size["T"], shape[axes.index("Y")], shape[axes.index("X")], axes, shape,
                 _voxel_size(tif, size["Z"]))


def _describe(tif: tifffile.TiffFile, url: str) -> _Grid:
    """The stack of a TIFF's first series, as tifffile reads it from the whole file's headers."""
    with tif:
        s = tif.series[0]
        return _stack(str(s.axes), tuple(int(n) for n in s.shape), url, tif)


def _describe_head(tif: tifffile.TiffFile, size: int, url: str) -> _Grid | None:
    """The stack of an ImageJ TIFF from its first page alone, which holds all ImageJ says of a hyperstack
    (channels, slices, frames); tifffile's series would look for the second page, behind the pixels. None where
    the first page does not settle it the way tifffile does (not ImageJ's, samples per pixel, an image count that
    is not channels x slices x frames, compressed or tiled pixels, a file too short for them): tifffile then
    reads the whole file's headers."""
    with tif:
        page, meta = tif.pages.first, tif.imagej_metadata
        if meta is None or page.axes != "YX" or not page.is_final:
            return None
        counts = [meta.get(k, 1) for k in ("frames", "slices", "channels")]
        if not all(isinstance(n, int) and n >= 1 for n in counts) \
                or meta.get("images", 1) != counts[0] * counts[1] * counts[2] \
                or page.dataoffsets[0] + counts[0] * counts[1] * counts[2] * page.nbytes > size:
            return None
        kept = [(a, n) for a, n in zip("TZC", counts) if n > 1] + list(zip("YX", page.shape))    # as tifffile
        return _stack("".join(a for a, _ in kept), tuple(int(n) for _, n in kept), url, tif)     # squeezes them


def _from_head(io: IO, url: str) -> _Grid | None:
    """The grid of a TIFF that is a deflated member of a zip readable by range, from the first HEAD bytes of the
    member; None when that cannot be done (no range reads, or a header that lies deeper in the file)."""
    path = url.find("/", url.find("://") + 3)               # "::" in the path, not in an IPv6 host, as io splits it
    at = url.find("::", path) if path >= 0 else -1
    if at < 0:
        return None
    outer, member = url[:at], url[at + 2:]
    try:
        fh = io.open(outer)
    except NeedsFetch:
        return None
    with fh:
        try:
            z = zipfile.ZipFile(fh)
            info = z.getinfo(member)
            stream = z.open(info)
        except (KeyError, NotImplementedError, RuntimeError, zipfile.BadZipFile):
            return None         # io.fetch says what is wrong with the member
        head = _Head(stream, info.file_size, HEAD)
        try:
            grid = _describe_head(tifffile.TiffFile(head), info.file_size, url)
        except Exception:
            if head.passed:
                return None
            raise
        finally:
            head.close()
            z.close()
        return None if head.passed else grid      # a reader may take the refused read for the file's end


def _grid(io: IO, url: str) -> _Grid:
    """The stack the ROIs were drawn on. A plain file or a stored member is read by range (its header only); of
    a deflated member the first bytes are inflated; a file that allows neither is staged whole."""
    try:
        return _describe(tifffile.TiffFile(io.open(url)), url)
    except NeedsFetch:
        pass
    grid = _from_head(io, url)
    return grid if grid is not None else _describe(tifffile.TiffFile(io.fetch(url)), url)


# ---------------------------------------------------------------------------------------------------------------
# ROIs on the grid


def _slice(r: _Roi, grid: _Grid, where: str) -> int:
    """The slice (1-based) an ROI's header names, 0 when it names none: the slice of its hyperstack position,
    else that of its stack position (ImageJ's stack order, channels fastest). A position the stack does not
    have raises."""
    c, z, t = r.czt
    if c > 0 or z > 0 or t > 0:
        if c > grid.channels or z > grid.slices or t > grid.frames:
            raise ValueError(f"{where}: ROI {r.name!r} is on channel {c}, slice {z}, frame {t} (hyperstack "
                             f"position, 0 = any), which the TIFF does not have ({grid.stack()}); is this the "
                             "stack the ROIs were drawn on?")
        return z
    if r.position > grid.channels * grid.slices:
        raise ValueError(f"{where}: ROI {r.name!r} names stack position {r.position}, and the TIFF has "
                         f"{grid.channels * grid.slices} ({grid.stack()}); is this the stack the ROIs were drawn "
                         "on?")
    return (r.position - 1) // grid.channels + 1 if r.position > 0 else 0


def _fill(edges: np.ndarray, y0: int, x0: int, h: int, w: int) -> np.ndarray:
    """The pixels of the box (y0, x0, h, w) that closed sub-paths enclose by the even-odd rule. An integer
    coordinate is a pixel corner (ImageJ's convention) and a pixel is inside when an odd number of edges cross
    its row right of its centre, so a sub-path inside another is a hole and one inside that an island."""
    xa, ya, xb, yb = edges.T
    # an edge crosses the rows r with min(ya, yb) <= r + 0.5 < max(ya, yb); every pixel of such a row whose centre
    # lies left of the crossing changes side
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5).astype(np.int64), y0, y0 + h)
    count = np.clip(np.ceil(np.maximum(ya, yb) - 0.5).astype(np.int64), y0, y0 + h) - lo
    edge = np.repeat(np.arange(len(edges)), count)
    if not edge.size:
        return np.zeros((h, w), bool)
    rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
    cross = xa[edge] + (xb[edge] - xa[edge]) * (rows + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
    left_of = np.clip(np.ceil(cross - 0.5).astype(np.int64) - x0, 0, w)         # columns left of the crossing
    flips = np.bincount((rows - y0) * (w + 1) + left_of, minlength=h * (w + 1)).reshape(h, w + 1)
    right = flips.sum(1, keepdims=True) - np.cumsum(flips, 1)                   # crossings right of each column
    return (right[:, :-1] % 2).astype(bool)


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


class _Mark(NamedTuple):
    """One ROI to paint: `value` in its box on the grid (y, x, h, w), clipped to it; `edges` is None for a
    rectangle, which fills its box."""
    value: int
    y: int
    x: int
    h: int
    w: int
    edges: np.ndarray | None


class _Label:
    """Pixel (z, y, x) holds the id of the ROI that covers (y, x), the same on every slice z; 0 where none does."""

    def __init__(self, grid: _Grid, marks: list[_Mark], top: int, rois: list[dict]):
        self._marks = marks
        self._masks: dict[int, np.ndarray] = {}     # an ROI's mask in its box, filled when a read first meets it
        self.axes = "zyx" if grid.slices > 1 else "yx"
        self.shape = (grid.slices, grid.ny, grid.nx) if grid.slices > 1 else (grid.ny, grid.nx)
        self.dtype = np.dtype("uint16" if top <= 65535 else "uint32")
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = "plane"           # a read costs no bytes; the outlines under a box are painted for each read
        self.rois = rois                # every ROI of the zip, for whoever asks: number, name, type, position, id

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        plane = self._paint(y0, y1, x0, x1)[yi][..., xi]
        if self.axes == "yx":
            return plane
        key = region.get("z", slice(None))
        if not isinstance(key, slice):
            _span(key, self.shape[0])               # an index the stack does not have raises
            return plane
        return np.repeat(plane[None], len(range(*key.indices(self.shape[0]))), axis=0)     # every slice alike

    def _paint(self, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for i, m in enumerate(self._marks):         # in zip order: where two ROIs overlap, the later one is kept
            a0, a1 = max(y0, m.y), min(y1, m.y + m.h)
            b0, b1 = max(x0, m.x), min(x1, m.x + m.w)
            if a0 >= a1 or b0 >= b1:
                continue
            part = out[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
            if m.edges is None:
                part[...] = m.value
                continue
            if i not in self._masks:
                self._masks[i] = _fill(m.edges, m.y, m.x, m.h, m.w)
            part[self._masks[i][a0 - m.y:a1 - m.y, b0 - m.x:b1 - m.x]] = m.value
        return out


def _names(params: dict, key: str) -> list[str]:
    value = params.get(key)
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value) \
            or len(set(value)) != len(value):
        raise ValueError(f"params.{key} must be a list of ROI names, each once, got {value!r}")
    return list(value)


def open_array(src: Source, io: IO) -> Array:
    exclude = _names(src.params, "exclude")
    ignore_slice = src.params.get("ignore_slice", False)
    if not isinstance(ignore_slice, bool):
        raise ValueError(f"params.ignore_slice must be true or false, got {ignore_slice!r}")
    zips = [u for u in src.urls if _name(u).lower().endswith(".zip")]
    rest = [u for u in src.urls if u not in zips]
    if len(zips) != 1 or len(rest) != 1:
        raise ValueError("urls must name one ImageJ ROI zip (a name ending in .zip) and the one TIFF stack it was "
                         f"drawn on, got {len(zips)} and {len(rest)} such urls")
    where = _name(zips[0])
    rois = _rois(io, zips[0])
    offers = f"the zip's ROIs are {_listing(rois)}"
    have = {r.name for r in rois}
    if missing := [n for n in exclude if n not in have]:
        raise ValueError(f"{where}: params.exclude names {missing}, which the zip does not hold; {offers}")
    kept = [r for r in rois if r.name not in exclude]
    if not kept:
        raise ValueError(f"{where}: params.exclude leaves no ROI; {offers}")
    for r in kept:
        plain = not r.subtype and not r.rounded and (r.kind in OUTLINES or r.kind == RECTANGLE)
        if not (r.composite or plain):
            raise ValueError(f"{where}: ROI {r.name!r} is a {'rounded ' if r.rounded else ''}{r.type_name()}, "
                             f"which is not read; {READ} are. params.exclude leaves an ROI out by name; {offers}")
        if (r.composite or r.kind in OUTLINES) and len(r.edges) < 3:
            raise ValueError(f"{where}: ROI {r.name!r}: an outline of {len(r.edges)} edge(s) has no interior")

    grid = _grid(io, rest[0])
    ny, nx = grid.ny, grid.nx
    deeper = [(r, z) for r in kept if (z := _slice(r, grid, where)) > 1]
    if deeper and not ignore_slice:
        raise ValueError(f"{where}: {len(deeper)} ROI(s) name a slice behind the first of the stack "
                         f"({grid.stack()}): "
                         + ", ".join(f"{r.name!r} slice {z}" for r, z in deeper[:LISTED])
                         + ". This snippet draws every ROI on every slice: right for outlines drawn on one view "
                         "of a stack (its first slice, a projection) that stand for the object through z. ROIs "
                         "that name different slices may each belong to its own slice, which this snippet does "
                         "not draw; where the record says they hold through the stack all the same, "
                         "params.ignore_slice: true draws them so, and params.exclude leaves an ROI out by name; "
                         f"{offers}")
    marks = []
    for r in kept:
        if r.composite or r.kind in OUTLINES:
            xs, ys = r.edges[:, 0], r.edges[:, 1]
            top, left = int(np.floor(ys.min())), int(np.floor(xs.min()))
            bottom, right = int(np.ceil(ys.max())), int(np.ceil(xs.max()))
            edges = r.edges
        else:
            (top, left, bottom, right), edges = r.box, None
        y, x = max(top, 0), max(left, 0)            # an area partly outside the image is clipped
        h, w = min(bottom, ny) - y, min(right, nx) - x
        if h <= 0 or w <= 0:
            raise ValueError(f"{where}: ROI {r.line()} has no pixel on the TIFF's {ny} x {nx} (y, x) grid; is "
                             "this the stack the ROIs were drawn on?")
        marks.append(_Mark(r.number, y, x, h, w, edges))
    ids = {r.number for r in kept}
    described = [{"number": r.number, "name": r.name, "type": r.type_name(), "position": r.where(),
                  "id": r.number if r.number in ids else 0} for r in rois]
    return _Label(grid, marks, len(rois), described)
