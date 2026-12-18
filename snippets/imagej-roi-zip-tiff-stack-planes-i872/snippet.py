"""An ImageJ ROI zip (a RoiSet of the ROI Manager: one .roi per object) drawn on the planes of the TIFF stack it
was made on, as a label (zyx; yx for a TIFF of one plane).

urls: the ROI zip and its TIFF, each a plain URL or a zip member (the ROI zip may be a zip nested in a zip). Every
ROI lies on the plane its own header names (the hyperstack position, else the stack position). Polygon, freehand
and traced outlines and rectangles are filled, point ROIs mark the pixel of each point. The TIFF gives the grid
(planes, y, x, voxel size) from its header: none of its pixels are read, and of a deflated zip member only the
first bytes are inflated. No ImageJ ROI library is on the harness allowlist, so the .roi files are parsed here.
See README.md."""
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
RECTANGLE, POINT = 1, 10
READ = "polygon, freehand and traced outlines, rectangles and points"
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
HEADER, HEADER2 = 64, 52        # bytes of the header, and of the second header up to the counters' offset
HEAD = 1 << 20                  # bytes of a deflated TIFF member inflated for its header before it is staged whole
RADIUS_MAX = 64
LISTED = 60                     # ROIs an error lists
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form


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

    @property
    def planes(self) -> int:
        return self.slices * self.frames

    def stack(self) -> str:
        return (f"tifffile axes {self.axes!r} {self.shape}: {self.channels} channel(s), {self.slices} slice(s), "
                f"{self.frames} frame(s)")


class _Roi(NamedTuple):
    """One .roi of the zip: what its header says, and its geometry in image coordinates."""
    number: int                 # 1-based position among the zip's .roi members
    name: str                   # the member's name without '.roi'
    kind: int
    subtype: int
    composite: bool
    rounded: bool
    box: tuple[int, int, int, int]              # top, left, bottom, right
    czt: tuple[int, int, int]                   # hyperstack position, 1-based, 0 for none
    position: int                               # stack position, 1-based, 0 for none
    xs: np.ndarray                              # vertices or points
    ys: np.ndarray
    at: tuple[int, ...]                         # per point: its own stack position, 0 for none

    def type_name(self) -> str:
        if self.composite:
            return "composite"
        name = ROI_TYPES.get(self.kind, f"type {self.kind}")
        return f"{name} ({SUBTYPES.get(self.subtype, f'subtype {self.subtype}')})" if self.subtype else name

    def where(self) -> str:
        c, z, t = self.czt
        if c or z or t:
            return f"channel {c}, slice {z}, frame {t}"
        if self.position:
            return f"stack position {self.position}"
        if any(self.at):
            return f"stack positions of its points {min(self.at)}..{max(self.at)}"
        return "no position"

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


def _roi(b: bytes, member: str, number: int) -> _Roi:
    """One .roi: the 64-byte big-endian header, the coordinates after it and, through the second header, the
    hyperstack position and a multi-point ROI's per-point stack positions."""
    name = member[:-4] if member.lower().endswith(".roi") else member
    if len(b) < HEADER or b[:4] != b"Iout":
        raise ValueError(f"{member}: not an ImageJ .roi (starts with {b[:4]!r}, {len(b)} bytes)")
    version, kind = struct.unpack_from(">hB", b, 4)
    top, left, bottom, right, n = struct.unpack_from(">4hH", b, 8)
    shape_size, = struct.unpack_from(">i", b, 36)
    subtype, options = struct.unpack_from(">hH", b, 48)
    arc, position, header2 = struct.unpack_from(">hii", b, 54)
    czt, counters = (0, 0, 0), 0
    if 0 < header2 and header2 + HEADER2 <= len(b):
        czt = struct.unpack_from(">3i", b, header2 + 4)
        counters, = struct.unpack_from(">i", b, header2 + 48)
    xs = ys = np.zeros(0)
    at: tuple[int, ...] = ()
    lists = kind in OUTLINES or kind == POINT
    if lists and shape_size <= 0:
        if n == 0:              # more than 65535 coordinates: the count is in the 4 bytes after the short
            n, = struct.unpack_from(">i", b, 18)
        floats = bool(options & SUB_PIXEL) and version >= 222
        if n < 0 or HEADER + (12 if floats else 4) * n > len(b):
            raise ValueError(f"{member}: {len(b)} bytes are too few for {n} coordinates"
                             + (" with sub-pixel values" if floats else ""))
        if floats:              # n int16 x, n int16 y, then n float x, n float y in image coordinates
            xy = np.frombuffer(b, ">f4", 2 * n, HEADER + 4 * n).astype("f8")
            xs, ys = xy[:n], xy[n:]
        else:                   # int16 offsets from the bounding box corner; ImageJ reads a negative one as 0
            xy = np.maximum(np.frombuffer(b, ">i2", 2 * n, HEADER), 0).astype("f8")
            xs, ys = xy[:n] + left, xy[n:] + top
        if kind == POINT:
            at = (0,) * n
            if version >= 228 and counters > 0:     # low byte: the point's counter; above it, its stack position
                if counters + 4 * n > len(b):
                    raise ValueError(f"{member}: the counter block of {n} points at byte {counters} passes the "
                                     f"file's {len(b)} bytes")
                at = tuple(v >> 8 for v in struct.unpack_from(f">{n}i", b, counters))
    return _Roi(number, name, kind, subtype, shape_size > 0, kind == RECTANGLE and arc > 0,
                (top, left, bottom, right), (int(czt[0]), int(czt[1]), int(czt[2])), position, xs, ys, at)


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


def _voxel_size(tif: tifffile.TiffFile, plane_axis: str) -> dict[str, float] | None:
    """y and x (and z, for planes that are the file's Z) from OME PhysicalSize, or from ImageJ's unit with
    X/YResolution and spacing; None when the file does not say."""
    out = {}
    if tif.is_ome:
        img = tifffile.xml2dict(tif.ome_metadata)["OME"]["Image"]
        px = (img[0] if isinstance(img, list) else img)["Pixels"]
        for a in "zyx" if plane_axis == "Z" else "yx":
            v, unit = px.get(f"PhysicalSize{a.upper()}"), px.get(f"PhysicalSize{a.upper()}Unit", "µm")
            if v and unit in NM:
                out[a] = float(v) * NM[unit]
    elif tif.is_imagej and tif.imagej_metadata.get("unit") in NM:
        scale, tags = NM[tif.imagej_metadata["unit"]], tif.pages[0].tags
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = tags[tag].value if tag in tags else (0, 0)
            if num:
                out[a] = den / num * scale
        spacing = tif.imagej_metadata.get("spacing")
        if out and plane_axis == "Z" and isinstance(spacing, (int, float)) and spacing > 0:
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
                             "ROIs on: one Y and one X, and at most one each of channels (C), slices (Z, or the "
                             "pages I/Q of a plain multi-page TIFF) and frames (T)")
        size[key] *= n
    if "Y" not in axes or "X" not in axes:
        raise ValueError(f"{_name(url)}: tifffile axes {axes!r} {shape} have no Y and X")
    if size["Z"] > 1 and size["T"] > 1:
        raise ValueError(f"{_name(url)}: tifffile axes {axes!r} {shape} have {size['Z']} slices and {size['T']} "
                         "frames; a label has one plane axis (z), so ROIs are placed on a stack of slices or of "
                         "frames, not on both")
    return _Grid(size["C"], size["Z"], size["T"], shape[axes.index("Y")], shape[axes.index("X")], axes, shape,
                 _voxel_size(tif, "T" if size["T"] > 1 else "Z"))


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


def _stack_plane(position: int, grid: _Grid, what: str) -> int:
    """The plane (0-based) of a 1-based position in ImageJ's stack order, channels fastest."""
    if position > grid.channels * grid.planes:
        raise ValueError(f"{what} names stack position {position}, and the TIFF has "
                         f"{grid.channels * grid.planes} ({grid.stack()}); is this the stack the ROIs were drawn on?")
    return (position - 1) // grid.channels


def _plane(r: _Roi, grid: _Grid, where: str) -> int | None:
    """The plane (0-based) an ROI's header names; None when it names none. The channel is not used."""
    c, z, t = r.czt
    what = f"{where}: ROI {r.name!r}"
    if c > 0 or z > 0 or t > 0:
        if c > grid.channels or z > grid.slices or t > grid.frames:
            raise ValueError(f"{what} is on channel {c}, slice {z}, frame {t} (hyperstack position, 0 = any), "
                             f"which the TIFF does not have ({grid.stack()}); is this the stack the ROIs were "
                             "drawn on?")
        k = t if grid.frames > 1 else z
        return k - 1 if k > 0 else (0 if grid.planes == 1 else None)
    if r.position > 0:
        return _stack_plane(r.position, grid, what)
    return 0 if grid.planes == 1 else None


def _fill(xs: np.ndarray, ys: np.ndarray) -> tuple[int, int, np.ndarray]:
    """A closed outline as (y, x, mask), y and x being the image position of mask[0, 0]. An integer coordinate is
    a pixel corner (ImageJ's convention), and the mask is the pixels whose centres the outline encloses (even-odd
    rule)."""
    y0, x0 = int(np.floor(ys.min())), int(np.floor(xs.min()))
    h, w = max(int(np.ceil(ys.max())) - y0, 1), max(int(np.ceil(xs.max())) - x0, 1)
    xa, ya, xb, yb = xs, ys, np.roll(xs, -1), np.roll(ys, -1)
    # an edge crosses the rows r with min(ya, yb) <= r + 0.5 < max(ya, yb); every pixel of such a row whose centre
    # lies left of the crossing changes side, so a pixel is inside when an odd number of crossings lie right of it
    lo = np.ceil(np.minimum(ya, yb) - 0.5).astype(np.int64)
    count = np.ceil(np.maximum(ya, yb) - 0.5).astype(np.int64) - lo
    edge = np.repeat(np.arange(len(xs)), count)
    if not edge.size:
        return y0, x0, np.zeros((h, w), bool)
    rows = lo[edge] + np.arange(edge.size) - np.repeat(np.cumsum(count) - count, count)
    cross = xa[edge] + (xb[edge] - xa[edge]) * (rows + 0.5 - ya[edge]) / (yb[edge] - ya[edge])
    left_of = np.clip(np.ceil(cross - 0.5).astype(np.int64) - x0, 0, w)         # columns left of the crossing
    flips = np.zeros((h, w + 1), np.int64)
    np.add.at(flips, (rows - y0, left_of), 1)
    right = flips.sum(1, keepdims=True) - np.cumsum(flips, 1)                   # crossings right of each column
    return y0, x0, (right[:, :-1] % 2).astype(bool)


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
    """One thing to paint on one plane: `value` where `mask` is set (everywhere when it is None), at (y, x)."""
    value: int
    y: int
    x: int
    h: int
    w: int
    mask: np.ndarray | None


class _Label:
    """Pixel (z, y, x) holds the id of the ROI that covers it on plane z, 0 where none does."""

    def __init__(self, grid: _Grid, marks: dict[int, list[_Mark]], top: int, rois: list[dict]):
        self._marks = marks
        self.axes = "zyx" if grid.planes > 1 else "yx"
        self.shape = (grid.planes, grid.ny, grid.nx) if grid.planes > 1 else (grid.ny, grid.nx)
        self.dtype = np.dtype("uint16" if top <= 65535 else "uint32")
        self.voxel_size_nm = grid.voxel_size_nm
        self.access = "plane"           # a read costs no bytes; the marks of a plane are painted for each read
        self.rois = rois                # every ROI of the zip, for whoever asks: number, name, type, plane, id

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ny, nx = self.shape[-2:]
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        if self.axes == "yx":
            return self._paint(0, y0, y1, x0, x1)[yi][..., xi]
        z0, z1, zi = _span(region.get("z", slice(None)), self.shape[0])
        out = np.zeros((z1 - z0, y1 - y0, x1 - x0), self.dtype)
        for z in set(np.atleast_1d(zi + z0).tolist()) & set(self._marks):
            out[z - z0] = self._paint(z, y0, y1, x0, x1)
        return out[zi][..., yi, :][..., xi]

    def _paint(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for m in self._marks.get(z, ()):            # in zip order: where two ROIs overlap, the later one is kept
            a0, a1 = max(y0, m.y), min(y1, m.y + m.h)
            b0, b1 = max(x0, m.x), min(x1, m.x + m.w)
            if a0 < a1 and b0 < b1:
                part = out[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
                if m.mask is None:
                    part[...] = m.value
                else:
                    part[m.mask[a0 - m.y:a1 - m.y, b0 - m.x:b1 - m.x]] = m.value
        return out


def _names(params: dict, key: str) -> list[str] | None:
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value) \
            or len(set(value)) != len(value):
        raise ValueError(f"params.{key} must be a list of ROI names, each once, got {value!r}")
    return list(value)


def open_array(src: Source, io: IO) -> Array:
    exclude, classes = _names(src.params, "exclude") or [], _names(src.params, "classes")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number from 0 to {RADIUS_MAX}, got {radius!r}")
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
    if classes is not None:
        if unlisted := sorted({r.name for r in kept if r.name not in classes}):
            raise ValueError(f"{where}: params.classes {classes} lacks the ROI name(s) {unlisted}: list every "
                             f"name in the order of the ids, or leave an ROI out with params.exclude; {offers}")
        if overlap := [n for n in exclude if n in classes]:
            raise ValueError(f"{where}: {overlap} are in both params.classes and params.exclude")
    for r in kept:
        if r.composite or r.subtype or r.rounded or not (r.kind in OUTLINES or r.kind in (RECTANGLE, POINT)):
            raise ValueError(f"{where}: ROI {r.name!r} is a {'rounded ' if r.rounded else ''}{r.type_name()}, "
                             f"which is not read; {READ} are. params.exclude leaves an ROI out by name; {offers}")
        if r.kind in OUTLINES and len(r.xs) < 3:
            raise ValueError(f"{where}: ROI {r.name!r}: an outline of {len(r.xs)} points has no interior")
        if r.kind == POINT and not len(r.xs):
            raise ValueError(f"{where}: ROI {r.name!r} is a point ROI without a point")

    grid = _grid(io, rest[0])
    ny, nx = grid.ny, grid.nx
    d = np.arange(-radius, radius + 1)
    disc = d[:, None] ** 2 + d[None, :] ** 2 <= radius ** 2             # the pixels a point marks
    marks: dict[int, list[_Mark]] = {}
    unplaced, ids, on = [], {}, {}
    for r in kept:
        value = ids[r.number] = classes.index(r.name) + 1 if classes is not None else r.number
        plane = _plane(r, grid, where)
        if r.kind == POINT:
            planes = []
            for x, y, own in zip(r.xs.tolist(), r.ys.tolist(), r.at):
                row, col = int(np.floor(y)), int(np.floor(x))           # a point marks the pixel it lies in
                if not (0 <= row < ny and 0 <= col < nx):
                    raise ValueError(f"{where}: ROI {r.name!r}: point x={x:g} y={y:g} lies outside the TIFF's "
                                     f"{ny} x {nx} (y, x) grid; is this the stack the ROIs were drawn on?")
                k = plane
                if own > 0:     # a multi-point ROI's point on its own slice
                    k = _stack_plane(own, grid, f"{where}: ROI {r.name!r}: a point")
                    if plane is not None and grid.planes > 1 and any(r.czt + (r.position,)) and k != plane:
                        raise ValueError(f"{where}: ROI {r.name!r} is on {r.where()} (plane {plane}) and one of "
                                         f"its points on stack position {own} (plane {k}) of {grid.stack()}")
                if k is None:
                    unplaced.append(r)
                    break
                planes.append(k)
                marks.setdefault(k, []).append(_Mark(value, row - radius, col - radius, 2 * radius + 1,
                                                     2 * radius + 1, disc))
            on[r.number] = sorted(set(planes))
            continue
        if plane is None:
            unplaced.append(r)
            continue
        on[r.number] = [plane]
        if r.kind == RECTANGLE:
            top, left, bottom, right = r.box
            mark = _Mark(value, top, left, bottom - top, right - left, None)
        else:
            y, x, mask = _fill(r.xs, r.ys)
            mark = _Mark(value, y, x, mask.shape[0], mask.shape[1], mask)
        if mark.h <= 0 or mark.w <= 0 or mark.y >= ny or mark.x >= nx or mark.y + mark.h <= 0 or mark.x + mark.w <= 0:
            raise ValueError(f"{where}: ROI {r.line()} has no pixel on the TIFF's {ny} x {nx} (y, x) grid; is "
                             "this the stack the ROIs were drawn on?")
        marks.setdefault(plane, []).append(mark)
    if unplaced:
        raise ValueError(f"{where}: {len(unplaced)} ROI(s) name no plane of the stack ({grid.stack()}): "
                         f"{', '.join(repr(r.name) for r in unplaced[:LISTED])}. ImageJ shows such an ROI on "
                         "every plane; this snippet draws an ROI only on the plane its header names, and "
                         f"params.exclude leaves an ROI out by name; {offers}")
    top = len(classes) if classes is not None else len(rois)
    described = [{"number": r.number, "name": r.name, "type": r.type_name(), "position": r.where(),
                  "planes": on.get(r.number, []), "id": ids.get(r.number, 0)} for r in rois]
    return _Label(grid, marks, top, described)
