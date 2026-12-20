"""An ImageJ ROI zip (a RoiSet of the ROI Manager: one .roi per object or event) drawn on the frames of the ImageJ
TIFF movie it was made on, as a label with a t axis (tyx): every frame of the movie, each ROI on the frame its own
header names, so that frame i of the label is frame i of the movie.

urls: the ROI zip and its movie. The movie gives the grid (frames, y, x, pixel size) from the ImageJ header of its
first page: none of its pixels are read. Point ROIs mark the pixel of each point (or a disc, `radius`); polygon,
freehand and traced outlines and rectangles are filled. No ImageJ ROI library is on the harness allowlist, so the
.roi files are parsed here. See README.md."""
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
READ = "points, polygon, freehand and traced outlines and rectangles"
SUB_PIXEL = 128                 # header option bit: float coordinates follow the int16 ones
HEADER, HEADER2 = 64, 52        # bytes of the header, and of the second header up to the counters' offset
RADIUS_MAX = 64
LISTED = 60                     # ROIs an error lists
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00b5m": 1e3,   # micro sign, Greek mu,
      "micron": 1e3, "microns": 1e3, "micrometer": 1e3, "mm": 1e6, "cm": 1e7}          # ImageJ's escaped form


class _Movie(NamedTuple):
    """What the ImageJ header of the TIFF's first page says of the movie the ROIs were drawn on."""
    channels: int
    frames: int
    ny: int
    nx: int
    says: str                   # the header's own words, for the errors
    voxel_size_nm: dict[str, float] | None

    def stack(self) -> str:
        return f"{self.frames} frame(s) of {self.ny} x {self.nx} (y, x), {self.channels} channel(s); {self.says}"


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
# the movie's header


def _pixel_size(meta: dict, page: tifffile.TiffPage) -> dict[str, float] | None:
    """y and x from ImageJ's unit and the page's X/YResolution (pixels per unit); None when the file does not
    say. A movie has no z."""
    scale = NM.get(str(meta.get("unit", "")).strip().lower())
    out = {}
    if scale is not None:
        for a, tag in (("y", "YResolution"), ("x", "XResolution")):
            num, den = page.tags[tag].value if tag in page.tags else (0, 0)
            if num > 0 and den > 0:
                out[a] = den / num * scale
    return out if len(out) == 2 else None


def _movie(io: IO, url: str) -> _Movie:
    """The movie the ROIs were drawn on, from the first page of its TIFF: the page's height and width and the
    ImageJ header's count of frames. A plain file or a stored zip member is read by range (its first block); a
    file that cannot be is staged whole."""
    name = _name(url)
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    with fh:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{name}: not a TIFF ({e}); the url whose name does not end in .zip must be the "
                             "ImageJ TIFF movie the ROIs were drawn on") from None
        with tif:
            page = tif.pages.first
            meta = tif.imagej_metadata
            ny, nx = int(page.imagelength), int(page.imagewidth)
            if meta is None:
                raise ValueError(f"{name}: the first page ({ny} x {nx} {page.dtype}) has no ImageJ header (its "
                                 f"description starts {page.description[:80]!r}), so the file does not say how "
                                 "many frames it holds; this snippet reads the frame count of an ImageJ TIFF "
                                 "(ImageJ=..., images=N, frames=N)")
            stated = {k: meta[k] for k in ("images", "channels", "slices", "frames") if k in meta}
            says = "ImageJ header " + (", ".join(f"{k}={v}" for k, v in stated.items()) or "of one image")
            if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in stated.values()):
                raise ValueError(f"{name}: {says}: the counts are not whole numbers from 1")
            images, channels = stated.get("images", 1), stated.get("channels", 1)
            slices, frames = stated.get("slices", 1), stated.get("frames", 1)
            if channels * slices * frames != images:    # ImageJ then opens the pages as a plain stack of slices
                channels, slices, frames = 1, images, 1
            if slices > 1:
                raise ValueError(f"{name}: {says}: the pages are {slices} slices"
                                 + (f" in each of {frames} frames" if frames > 1 else "")
                                 + ", not the frames of a movie. This snippet presents a label with a t axis for "
                                 "a TIFF whose ImageJ header calls its pages frames (frames=N, with channels=C "
                                 "beside them)")
            return _Movie(channels, frames, ny, nx, says, _pixel_size(meta, page))


# ---------------------------------------------------------------------------------------------------------------
# ROIs on the frames


def _stack_frame(position: int, movie: _Movie, what: str) -> int:
    """The frame (0-based) of a 1-based position in ImageJ's stack order, channels fastest."""
    if position > movie.channels * movie.frames:
        raise ValueError(f"{what} names stack position {position}, and the movie has "
                         f"{movie.channels * movie.frames} ({movie.stack()}); is this the movie the ROIs were "
                         "drawn on?")
    return (position - 1) // movie.channels


def _frame(r: _Roi, movie: _Movie, where: str) -> int | None:
    """The frame (0-based) an ROI's header names; None when it names none. The channel is not used.

    A hyperstack position (channel, slice, frame) names the frame directly, or, on a movie whose ROIs were made
    while ImageJ counted its pages as slices, as the slice: the movie has one page a frame, so page k is slice k
    of the one reading and frame k of the other. An ROI on a slice past 1 and a frame past 1 is on no page of
    a movie without slices. The ROI's name is not read: the ROI Manager makes it from where the ROI was when it
    was added and keeps it when the ROI is moved."""
    c, z, t = r.czt
    what = f"{where}: ROI {r.name!r}"
    if c > 0 or z > 0 or t > 0:
        if (z > 1 and t > 1) or c > movie.channels or max(z, t) > movie.frames:
            raise ValueError(f"{what} is on channel {c}, slice {z}, frame {t} (hyperstack position, 0 = any), "
                             f"which the movie does not have ({movie.stack()}); is this the movie the ROIs were "
                             "drawn on?")
        k = t if t > 1 else z if z > 1 else t       # (c, 1, 1) is frame 1; (c, 1, 0) is slice 1 of any frame
        return k - 1 if k > 0 else (0 if movie.frames == 1 else None)
    if r.position > 0:
        return _stack_frame(r.position, movie, what)
    return 0 if movie.frames == 1 else None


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
    """One thing to paint on one frame: `value` where `mask` is set (everywhere when it is None), at (y, x)."""
    value: int
    y: int
    x: int
    h: int
    w: int
    mask: np.ndarray | None


class _Label:
    """Pixel (t, y, x) holds the id of the ROI that covers it on frame t, 0 where none does."""

    def __init__(self, movie: _Movie, marks: dict[int, list[_Mark]], top: int, rois: list[dict]):
        self._marks = marks
        self.axes = "tyx"
        self.shape = (movie.frames, movie.ny, movie.nx)
        self.dtype = np.dtype("uint16" if top <= 65535 else "uint32")
        self.voxel_size_nm = movie.voxel_size_nm
        self.access = "plane"           # a read costs no bytes; the marks of a frame are painted for each read
        self.rois = rois                # every ROI of the zip, for whoever asks: number, name, type, frames, id

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        nt, ny, nx = self.shape
        y0, y1, yi = _span(region.get("y", slice(None)), ny)
        x0, x1, xi = _span(region.get("x", slice(None)), nx)
        t0, t1, ti = _span(region.get("t", slice(None)), nt)
        out = np.zeros((t1 - t0, y1 - y0, x1 - x0), self.dtype)
        for t in set(np.atleast_1d(ti + t0).tolist()) & set(self._marks):
            out[t - t0] = self._paint(t, y0, y1, x0, x1)
        return out[ti][..., yi, :][..., xi]

    def _paint(self, t: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        for m in self._marks.get(t, ()):            # in zip order: where two ROIs overlap, the later one is kept
            a0, a1 = max(y0, m.y), min(y1, m.y + m.h)
            b0, b1 = max(x0, m.x), min(x1, m.x + m.w)
            if a0 < a1 and b0 < b1:
                part = out[a0 - y0:a1 - y0, b0 - x0:b1 - x0]
                if m.mask is None:
                    part[...] = m.value
                else:
                    part[m.mask[a0 - m.y:a1 - m.y, b0 - m.x:b1 - m.x]] = m.value
        return out


def open_array(src: Source, io: IO) -> Array:
    exclude = src.params.get("exclude") or []
    if not isinstance(exclude, (list, tuple)) or not all(isinstance(v, str) for v in exclude) \
            or len(set(exclude)) != len(exclude):
        raise ValueError(f"params.exclude must be a list of ROI names, each once, got {exclude!r}")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number from 0 to {RADIUS_MAX}, got {radius!r}")
    zips = [u for u in src.urls if _name(u).lower().endswith(".zip")]
    rest = [u for u in src.urls if u not in zips]
    if len(zips) != 1 or len(rest) != 1:
        raise ValueError("urls must name one ImageJ ROI zip (a name ending in .zip) and the one ImageJ TIFF movie "
                         f"it was drawn on, got {len(zips)} and {len(rest)} such urls")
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
        if r.composite or r.subtype or r.rounded or not (r.kind in OUTLINES or r.kind in (RECTANGLE, POINT)):
            raise ValueError(f"{where}: ROI {r.name!r} is a {'rounded ' if r.rounded else ''}{r.type_name()}, "
                             f"which is not read; {READ} are. params.exclude leaves an ROI out by name; {offers}")
        if r.kind in OUTLINES and len(r.xs) < 3:
            raise ValueError(f"{where}: ROI {r.name!r}: an outline of {len(r.xs)} points has no interior")
        if r.kind == POINT and not len(r.xs):
            raise ValueError(f"{where}: ROI {r.name!r} is a point ROI without a point")

    movie = _movie(io, rest[0])
    ny, nx = movie.ny, movie.nx
    d = np.arange(-radius, radius + 1)
    disc = d[:, None] ** 2 + d[None, :] ** 2 <= radius ** 2             # the pixels a point marks
    marks: dict[int, list[_Mark]] = {}
    unplaced, on = [], {}
    for r in kept:
        frame = _frame(r, movie, where)
        if r.kind == POINT:
            frames = []
            for x, y, own in zip(r.xs.tolist(), r.ys.tolist(), r.at):
                row, col = int(np.floor(y)), int(np.floor(x))           # a point marks the pixel it lies in
                if not (0 <= row < ny and 0 <= col < nx):
                    raise ValueError(f"{where}: ROI {r.name!r}: point x={x:g} y={y:g} lies outside the movie's "
                                     f"{ny} x {nx} (y, x) grid; is this the movie the ROIs were drawn on?")
                k = frame
                if own > 0:     # a multi-point ROI's point on its own frame
                    k = _stack_frame(own, movie, f"{where}: ROI {r.name!r}: a point")
                    if frame is not None and movie.frames > 1 and any(r.czt + (r.position,)) and k != frame:
                        raise ValueError(f"{where}: ROI {r.name!r} is on {r.where()} (frame {frame + 1}) and one "
                                         f"of its points on stack position {own} (frame {k + 1}) of "
                                         f"{movie.stack()}")
                if k is None:
                    unplaced.append(r)
                    break
                frames.append(k)
                marks.setdefault(k, []).append(_Mark(r.number, row - radius, col - radius, 2 * radius + 1,
                                                     2 * radius + 1, disc))
            on[r.number] = sorted(set(frames))
            continue
        if frame is None:
            unplaced.append(r)
            continue
        on[r.number] = [frame]
        if r.kind == RECTANGLE:
            top, left, bottom, right = r.box
            mark = _Mark(r.number, top, left, bottom - top, right - left, None)
        else:
            y, x, mask = _fill(r.xs, r.ys)
            mark = _Mark(r.number, y, x, mask.shape[0], mask.shape[1], mask)
        if mark.h <= 0 or mark.w <= 0 or mark.y >= ny or mark.x >= nx or mark.y + mark.h <= 0 or mark.x + mark.w <= 0:
            raise ValueError(f"{where}: ROI {r.line()} has no pixel on the movie's {ny} x {nx} (y, x) grid; is "
                             "this the movie the ROIs were drawn on?")
        marks.setdefault(frame, []).append(mark)
    if unplaced:
        raise ValueError(f"{where}: {len(unplaced)} ROI(s) name no frame of the movie ({movie.stack()}): "
                         f"{', '.join(repr(r.name) for r in unplaced[:LISTED])}. ImageJ shows such an ROI on "
                         "every frame; this snippet draws an ROI only on the frame its header names (its name "
                         "is a label that places nothing), and params.exclude leaves an ROI out by name; "
                         f"{offers}")
    described = [{"number": r.number, "name": r.name, "type": r.type_name(), "position": r.where(),
                  "frames": on.get(r.number, []), "id": r.number if r.number in on else 0} for r in rois]
    return _Label(movie, marks, len(rois), described)
