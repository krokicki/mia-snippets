"""Palette PNG pictures of differing height and width whose palette is a ramp of one colour (entry i is i times
the colour, e.g. (i, 0, 0)), read as the stored index (a raw, zyx uint8), and the LabelMe JSON files beside them
(`<stem>.json` for `<stem>.png`), whose shapes are drawn on the same planes as ids (a label, zyx uint16): a
`polygon` or `rectangle` is filled, a `linestrip` or `line` is drawn as an open line one pixel wide.

An array has one shape, so every plane is a canvas (height, width): a picture's pixels, or its shapes, sit
unchanged in the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled. The canvas
is `params.canvas`, or, without it, the largest height and the largest width among the pictures, read from every
picture's PNG header at open.

The urls name the pictures (`.png`) and, for a label, the pictures and their annotation files (`.json`), by glob
or one by one. The pictures give the plane order and each plane's size for a raw and for a label alike, so a raw
and a label that name the same pictures have the same planes at the same places. `params.classes` names the
shape labels a label array draws; no pixel is decoded and no shape drawn at open.
"""
import json
import struct
import zlib

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33                       # a PNG's signature (8) and its IHDR chunk (length 4, type 4, data 13, CRC 4)
PALETTE, GREY = 3, 0            # IHDR colour types
DEPTHS = (1, 2, 4, 8)           # the bit depths a palette PNG may have
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READS = ("this snippet reads palette PNGs (colour type 3) whose palette is a ramp of one colour, each of R, G "
         "and B of entry i being 0 or i, as the stored index")
WHOLE_ZIP = 16 << 20            # a zip up to this size is staged whole, once: its directory and members are
                                # then one request together where each deflated member is one of its own
FILLED = ("polygon", "rectangle")       # the LabelMe shape types that enclose an area, which is filled
LINES = ("linestrip", "line")           # and those that are an open line, which is drawn one pixel wide
ID_MODES = ("instance", "semantic")
MAX_ID = int(np.iinfo(np.uint16).max)
LIMIT = 1e9                     # a coordinate beyond it (or NaN, or infinite) is not a pixel position

Size = tuple[int, int]                  # height, width
Drawn = tuple[int, bool, np.ndarray]    # id, whether it is filled, points as (N, 2) float64 of x, y


class _Files:
    """Whole files, or their first bytes, through `io`: by range where a file can be read so (a plain url, a
    stored zip member), else staged (a deflated member, a server without Range)."""

    def __init__(self, io: IO):
        self._io = io

    def read(self, url: str, n: int = -1) -> bytes:
        try:
            with self._io.open(url) as fh:
                return fh.read(n)
        except NeedsFetch:
            with open(self._io.fetch(url), "rb") as fh:
                return fh.read(n)


def _stage_small_zips(io: IO, urls: tuple[str, ...]) -> None:
    """Stage each zip the urls name members of whole, once, when it is at most WHOLE_ZIP bytes: `io` then reads
    its directory and its members from that copy. Only a saving, so a zip that cannot be staged is read member
    by member."""
    zips: set[str] = set()
    for url in urls:
        i = url.find("::", url.find("/", url.find("://") + 3))
        if i < 0 or url[:i] in zips:
            continue
        zips.add(url[:i])
        try:
            with io.open(url[:i]) as fh:            # no bytes: the size is the HEAD's
                size = fh.seek(0, 2)
            if size <= WHOLE_ZIP:
                io.fetch(url[:i])
        except (NeedsFetch, HostNotAllowed):        # no Content-Length, or a job reading from its cache alone
            pass


def _head(head: bytes, url: str) -> tuple[int, int, int, int]:
    """(height, width, bit depth, colour type) from the first HEAD bytes of a PNG."""
    if head[:8] != PNG:
        raise ValueError(f"{url} is not a PNG (it starts {head[:8]!r}); the .png urls are the pictures")
    if len(head) < HEAD or head[8:16] != b"\x00\x00\x00\rIHDR":
        raise ValueError(f"{url}: a PNG that does not start with a 13-byte IHDR chunk")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if not width or not height:
        raise ValueError(f"{url}: its PNG header gives the size {height}x{width} (height x width)")
    return height, width, depth, colour


def _kind(depth: int, colour: int) -> str:
    return COLOURS.get(colour, f"colour type {colour}") + f" of {depth} bits"


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _indices(data: bytes, url: str) -> np.ndarray:
    """The stored palette indices of one palette PNG as (height, width) uint8, after checking that every index a
    pixel has is the brightness of its palette colour.

    A PNG decoder replaces each index by its colour. The index of a palette PNG and the sample of a grey PNG of
    the same bit depth are stored the same way (one sample per pixel, the same filters, the same interlacing), so
    the file is re-wrapped in memory as a grey PNG: the IHDR colour type is set from 3 to 0, the IDAT chunks are
    kept byte for byte and every other chunk is dropped. Decoding that gives the indices."""
    height, width, depth, colour = _head(data[:HEAD], url)
    if colour != PALETTE or depth not in DEPTHS:
        raise ValueError(f"{url} is a PNG of {_kind(depth, colour)} a sample; {READS}")
    out, pos, palette, pixels = [PNG, _chunk(b"IHDR", data[16:25] + bytes([GREY]) + data[26:29])], HEAD, None, False
    while True:
        if pos + 12 > len(data):
            raise ValueError(f"{url}: the PNG ends at byte {len(data)} without an IEND chunk (truncated?)")
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + n
        if end > len(data):
            raise ValueError(f"{url}: the PNG chunk {kind!r} at byte {pos} runs past the end of the file "
                             "(truncated?)")
        if kind == b"PLTE":
            palette = np.frombuffer(data, np.uint8, n - n % 3, pos + 8).reshape(-1, 3)
        elif kind == b"tRNS":
            raise ValueError(f"{url}: the palette has transparency (a tRNS chunk); {READS}, without transparency")
        elif kind == b"IDAT":
            out.append(data[pos:end])       # byte for byte, with its own CRC: the decoder checks it
            pixels = True
        elif kind == b"IEND":
            break
        pos = end
    if palette is None or not pixels:
        raise ValueError(f"{url}: a palette PNG without a {'PLTE' if palette is None else 'IDAT'} chunk")
    out.append(_chunk(b"IEND", b""))
    a = np.asarray(imagecodecs.png_decode(b"".join(out)))
    if a.shape != (height, width) or a.dtype != np.uint8:
        raise ValueError(f"{url}: decoded to {a.dtype} {a.shape}, not uint8 {(height, width)} as its header says")
    if depth < 8:
        # the decoder stretches a 1/2/4-bit grey sample to 0..255 (2-bit 0,1,2,3 -> 0,85,170,255): undo it exactly
        step = 255 // ((1 << depth) - 1)
        if np.any(a % step):
            raise ValueError(f"{url}: decoded {depth}-bit samples are not multiples of {step}, so the stored "
                             "indices cannot be recovered")
        a = a // step
    counts = np.bincount(a.ravel(), minlength=256)
    used = np.flatnonzero(counts)
    if used[-1] >= len(palette):
        raise ValueError(f"{url}: {int(counts[len(palette):].sum())} pixels have an index beyond the palette's "
                         f"{len(palette)} entries (the largest is {int(used[-1])})")
    colours = palette[used].astype(np.int64)
    ramp = ((colours == 0) | (colours == used[:, None])).all(axis=1) & (colours.max(axis=1) == used)
    if not ramp.all():
        i = int(used[~ramp][0])
        raise ValueError(f"{url}: palette entry {i} is {tuple(int(v) for v in palette[i])}, not {i} times one "
                         f"colour, and {int(counts[i])} of the {height}x{width} pixels have it "
                         f"({int((~ramp).sum())} of the {len(used)} entries that pixels use are not): the index "
                         f"of this file is not the brightness of its colour, so it is not read as an intensity; "
                         f"{READS}")
    return a


def _shown(value: object) -> str:
    """A value of a file for an error message, cut."""
    text = repr(value)
    return text if len(text) <= 160 else text[:160] + "..."


def _labelme(data: bytes, url: str) -> tuple[Size, list[dict]]:
    """(imageHeight, imageWidth) and the `shapes` entries of a LabelMe file, in file order, each checked to be an
    object with a label."""
    try:
        doc = json.loads(data)
    except ValueError as e:             # a JSON or a UTF-8 decoding error
        raise ValueError(f"{url} is not JSON ({e}; it starts {data[:16]!r})") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        keys = f"an object with the keys {sorted(doc)}" if isinstance(doc, dict) else _shown(doc)
        raise ValueError(f"{url}: a LabelMe file is an object with a 'shapes' list, imageHeight and imageWidth; "
                         f"this is {keys}")
    size = []
    for key in ("imageHeight", "imageWidth"):
        value = doc.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{url}: {key} is {value!r}, not an image size in pixels")
        size.append(value)
    for n, s in enumerate(doc["shapes"], 1):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            raise ValueError(f"{url}: shape {n} is not an object with a label: {_shown(s)}")
    return (size[0], size[1]), doc["shapes"]


def _type(s: dict) -> object:
    return s.get("shape_type", "polygon")       # files older than shape_type hold polygons


def _offered(shapes: list[dict]) -> str:
    """The labels of a file's shapes with the number of shapes of each type, for an error message."""
    found: dict[str, dict[str, int]] = {}
    for s in shapes:
        types = found.setdefault(s["label"], {})
        types[str(_type(s))] = types.get(str(_type(s)), 0) + 1
    if not found:
        return "no shapes"
    return ", ".join(f"{label!r} ({', '.join(f'{n} {t}' for t, n in sorted(types.items()))})"
                     for label, types in sorted(found.items()))


def _points(s: dict, where: str) -> np.ndarray:
    """A shape's points as (N, 2) x, y: a polygon's outline, a rectangle's as its four corners, a line's points."""
    kind = _type(s)
    if kind not in FILLED + LINES:
        raise ValueError(f"{where} is a {kind!r}; this snippet fills the shape types {FILLED} and draws {LINES} "
                         "as lines. Name the label in params.leave_out to leave its shapes out of this array")
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError, OverflowError):
        pts = np.zeros(0)
    good = pts.ndim == 2 and pts.shape[1] == 2 and bool((np.abs(pts) <= LIMIT).all())
    least, most = {"polygon": (3, None), "rectangle": (2, 2), "linestrip": (2, None), "line": (2, 2)}[kind]
    if not good or len(pts) < least or (most is not None and len(pts) > most):
        raise ValueError(f"{where} is not a {kind} of {least}{'' if most else ' or more'} x, y points that are "
                         f"numbers within +-{LIMIT:g}: {_shown(s.get('points'))}")
    if kind != "rectangle":
        return pts
    (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)       # the two corners are opposite ones, in any order
    return np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]])


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _inside(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres lie inside the closed
    outline, by the even-odd rule. The centre of pixel (row r, column c) is the point x = c, y = r. A centre
    exactly on an edge is inside when the outline's inside is on its right (or below it)."""
    xa, ya = pts[:, 0], pts[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb)), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb)), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(pts)), count)                           # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc), x0, x1).astype(np.int64) - x0          # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _line(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> tuple[np.ndarray, np.ndarray]:
    """(rows, columns) of the pixels of an open line through `pts` that lie in rows y0..y1 and columns x0..x1.

    A point lies in pixel (floor(y + 0.5), floor(x + 0.5)). Between two consecutive points P and Q, n being the
    larger of the differences of their pixels in x and in y, the pixels of the n + 1 points evenly spaced from P
    to Q on the straight piece between them are taken: the pixels of P and of Q and one for each whole step along
    the longer axis, an 8-connected line one pixel wide. Steps outside the window are not made, so a far point
    costs nothing."""
    p, q = pts[:-1], pts[1:]                                        # (pieces, 2)
    first, last = np.floor(p + 0.5), np.floor(q + 0.5)              # the pixels of P and Q (x, y), whole floats
    piece = np.arange(len(p))
    major = np.abs(last - first).argmax(axis=1)                     # the longer axis of a piece: 0 is x, 1 is y
    start, stop = first[piece, major], last[piece, major]
    n, way = np.abs(stop - start), np.where(stop < start, -1.0, 1.0)
    low_edge, high_edge = np.where(major == 0, x0, y0), np.where(major == 0, x1, y1) - 1
    # step i of 0..n is at pixel start + way * i of the longer axis
    low = np.maximum(np.where(way > 0, low_edge - start, start - high_edge), 0)
    high = np.minimum(np.where(way > 0, high_edge - start, start - low_edge), n)
    count = np.maximum(high - low + 1, 0).astype(np.intp)
    of = np.repeat(piece, count)
    i = low[of] + (np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count))
    t = i / np.where(n[of] == 0, 1, n[of])                          # 0 at P, 1 at Q
    a = start[of] + way[of] * i
    b = np.floor((1 - t) * p[of, 1 - major[of]] + t * q[of, 1 - major[of]] + 0.5)
    x, y = np.where(major[of] == 0, a, b), np.where(major[of] == 0, b, a)
    keep = (x >= x0) & (x < x1) & (y >= y0) & (y < y1)
    return y[keep].astype(np.intp), x[keep].astype(np.intp)


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


class _Planes:
    """One picture per z plane, each in the centre of a canvas. `sizes` holds the height and width of every
    picture when the canvas was measured from them; with a canvas the binding gives, each is read when its plane
    is."""
    axes = "zyx"                # z is there for one picture too
    access = "plane"            # one file per z plane: any y/x region costs that picture, or its annotation, whole
    voxel_size_nm = None        # neither a PNG header nor a LabelMe file states a pixel size

    def __init__(self, files: _Files, pictures: list[str], canvas: Size, sizes: list[Size] | None):
        self._files, self._pictures, self._canvas, self._sizes = files, pictures, canvas, sizes
        self.shape = (len(pictures), *canvas)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._pictures))[z], y, x)      # IndexError when out of range, like numpy
        planes = [self._part(k, y, x) for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        raise NotImplementedError

    def _fit(self, k: int, h: int, w: int) -> Size:
        """Where picture k, of h x w, starts on the canvas: (row, column)."""
        H, W = self._canvas
        if h > H or w > W:
            hint = ("the file changed since open" if self._sizes is not None else
                    "nothing is cropped, so give a canvas that holds the largest picture, or leave params.canvas "
                    "out: the snippet then measures the largest height and width itself and y and x of the "
                    "array's shape are the canvas")
            raise ValueError(f"{self._pictures[k]} is {h}x{w} (height x width) and does not fit the canvas "
                             f"{H}x{W}; {hint}")
        return (H - h) // 2, (W - w) // 2


class _Pictures(_Planes):
    """The raw: the palette indices of picture k in the centre of plane k."""
    dtype = np.dtype(np.uint8)

    def __init__(self, files: _Files, pictures: list[str], canvas: Size, sizes: list[Size] | None):
        super().__init__(files, pictures, canvas, sizes)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            url = self._pictures[k]
            data = self._files.read(url)
            h, w, _, _ = _head(data[:HEAD], url)
            oy, ox = self._fit(k, h, w)         # before decoding: a picture too large costs its bytes only
            plane = np.zeros(self._canvas, self.dtype)
            plane[oy:oy + h, ox:ox + w] = _indices(data, url)
            self._last = (k, plane)
        return self._last[1][y, x].copy()


class _Shapes(_Planes):
    """A label: the shapes of the LabelMe file of picture k, drawn on the picture's place in plane k."""
    dtype = np.dtype(np.uint16)

    def __init__(self, files: _Files, pictures: list[str], canvas: Size, sizes: list[Size] | None,
                 annotations: list[str], mode: str, classes: list[str], leave_out: list[str]):
        super().__init__(files, pictures, canvas, sizes)
        self._annotations, self._mode, self._classes, self._leave_out = annotations, mode, classes, leave_out
        self._last: tuple[int, Size, list[Drawn]] | None = None     # the last file parsed

    def _drawn(self, k: int) -> tuple[Size, list[Drawn]]:
        """The size of picture k and the shapes of its LabelMe file that this array draws, with their ids."""
        if self._last is not None and self._last[0] == k:
            return self._last[1], self._last[2]
        picture, url = self._pictures[k], self._annotations[k]
        size = self._sizes[k] if self._sizes is not None else _head(self._files.read(picture, HEAD), picture)[:2]
        grid, shapes = _labelme(self._files.read(url), url)
        if grid != size:
            raise ValueError(f"{url}: imageHeight x imageWidth is {grid[0]}x{grid[1]}, but its picture {picture} "
                             f"is {size[0]}x{size[1]} (height x width): the shapes are not on the picture's grid")
        drawn: list[Drawn] = []
        for n, s in enumerate(shapes, 1):
            label = s["label"]
            if label in self._leave_out:
                continue
            where = f"{url}: shape {n} ({label!r})"
            if label not in self._classes:
                raise ValueError(f"{where}: the label is neither in params.classes {self._classes} nor in "
                                 f"params.leave_out {self._leave_out}; the labels of this file are "
                                 f"{_offered(shapes)}")
            if self._mode == "instance" and s.get("group_id") is not None:
                raise ValueError(f"{where} has group_id {s['group_id']!r}: shapes grouped into one instance are "
                                 "not read with ids: instance")
            value = len(drawn) + 1 if self._mode == "instance" else self._classes.index(label) + 1
            drawn.append((value, _type(s) in FILLED, _points(s, where)))
        if len(drawn) > MAX_ID:
            raise ValueError(f"{url}: {len(drawn)} shapes to draw; the ids of a plane are uint16, at most {MAX_ID}")
        self._last = (k, size, drawn)
        return size, drawn

    def _part(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The asked part of plane k. Filled shapes are painted largest first, so the smaller of two that overlap
        is on top (file order breaks ties); the lines are drawn after them, in file order. Shape coordinates are
        the picture's, so everything is drawn at the picture's place and cut off at its border."""
        H, W = self._canvas
        y0, y1, yk = _window(y, H)
        x0, x1, xk = _window(x, W)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        (h, w), drawn = self._drawn(k)
        oy, ox = self._fit(k, h, w)
        # the asked window in the picture's own rows and columns, cut to the picture
        py0, py1, px0, px1 = max(y0 - oy, 0), min(y1 - oy, h), max(x0 - ox, 0), min(x1 - ox, w)
        if py0 < py1 and px0 < px1:
            part = out[py0 + oy - y0:py1 + oy - y0, px0 + ox - x0:px1 + ox - x0]
            filled = [d for d in drawn if d[1]]
            for value, _, pts in sorted(filled, key=lambda d: -_area(d[2])):    # stable: file order breaks ties
                (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)
                by0, by1 = int(np.clip(np.ceil(ya), py0, py1)), int(np.clip(np.floor(yb) + 1, py0, py1))
                bx0, bx1 = int(np.clip(np.ceil(xa), px0, px1)), int(np.clip(np.floor(xb) + 1, px0, px1))
                if by0 < by1 and bx0 < bx1:     # else the shape does not reach the asked region
                    part[by0 - py0:by1 - py0, bx0 - px0:bx1 - px0][_inside(pts, by0, by1, bx0, bx1)] = value
            for value, fill, pts in drawn:
                if not fill:
                    rows, columns = _line(pts, py0, py1, px0, px1)
                    part[rows - py0, columns - px0] = value
        return out[yk, xk]


def _stem(url: str) -> tuple[str, str]:
    """(a file's url without its extension, the extension in lower case)."""
    head, sep, name = url.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    return (head + sep + stem, ext.lower()) if dot else (url, "")


def _some(names: list[str]) -> str:
    """The first few of a list of names, and how many there are, for an error message."""
    return ", ".join(names[:3]) + (f", ... ({len(names)} in all)" if len(names) > 3 else "")


def _names(value: object, key: str) -> list[str] | None:
    if value is not None and not (isinstance(value, list) and value and len(set(map(str, value))) == len(value)
                                  and all(isinstance(v, str) and v for v in value)):
        raise ValueError(f"params.{key} must be a list of distinct shape labels, got {value!r}")
    return value


def _measure(files: _Files, pictures: list[str], judged: bool) -> list[Size]:
    """The height and width of every picture, from its PNG header. For a raw (`judged`), a file of a kind that is
    not read raises here, with how many there are of each kind."""
    heads = [_head(files.read(url, HEAD), url) for url in pictures]
    unread = [k for k, (_, _, depth, colour) in enumerate(heads) if colour != PALETTE or depth not in DEPTHS]
    if judged and unread:
        kinds: dict[str, int] = {}
        for _, _, depth, colour in heads:
            kinds[_kind(depth, colour)] = kinds.get(_kind(depth, colour), 0) + 1
        said = ", ".join(f"{n} {kind}" for kind, n in sorted(kinds.items(), key=lambda kv: -kv[1]))
        raise ValueError(f"{pictures[unread[0]]} is a PNG of {_kind(*heads[unread[0]][2:])} a sample, the first "
                         f"of {len(unread)} of a kind that is not read; the {len(heads)} pictures the urls name "
                         f"are: {said}. {READS[0].upper()}{READS[1:]}")
    return [(h, w) for h, w, _, _ in heads]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    canvas, mode = params.get("canvas"), params.get("ids")
    classes, leave_out = _names(params.get("classes"), "classes"), _names(params.get("leave_out"), "leave_out")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}; "
                         "without it the snippet measures the largest height and width itself")
    if mode is not None and mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}")
    if not src.urls:
        raise ValueError("the binding gives no url")
    _stage_small_zips(io, src.urls)
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    pictures = [u for u in urls if _stem(u)[1] == "png"]
    annotations = {_stem(u)[0]: u for u in urls if _stem(u)[1] == "json"}
    other = [u for u in urls if _stem(u)[1] not in ("png", "json")]
    if other:
        raise ValueError(f"{_some(other)}: not a .png or .json file. The urls are the pictures (.png) and, for a "
                         "label, the pictures and the LabelMe files beside them (.json)")
    if not pictures:
        raise ValueError(f"none of the urls is a .png ({_some(urls)}): the planes, their order and their sizes "
                         "are the pictures', for a label too, so give the raw's urls beside the .json files")
    if len(annotations) != len(urls) - len(pictures) or len({_stem(u)[0] for u in pictures}) != len(pictures):
        raise ValueError("two of the urls have the same name but for the case of their extension")
    files = _Files(io)
    if not annotations:         # a raw
        given = [key for key in ("classes", "leave_out", "ids") if params.get(key) is not None]
        if given:
            raise ValueError(f"params {given} are for a label, but the urls name pictures only ({_some(pictures)}); "
                             "a label's urls are the pictures and the LabelMe .json files beside them")
        sizes = None if canvas is not None else _measure(files, pictures, True)
        return _Pictures(files, pictures, _canvas(canvas, sizes), sizes)
    alone = sorted(set(annotations) - {_stem(u)[0] for u in pictures})
    bare = [u for u in pictures if _stem(u)[0] not in annotations]
    if alone or bare:
        raise ValueError(f"a label draws the .json file that has its picture's name: {len(bare)} of the "
                         f"{len(pictures)} pictures have none among the urls"
                         + (f" ({_some(bare)})" if bare else "")
                         + f" and {len(alone)} of the {len(annotations)} .json files have no picture"
                         + (f" ({_some([annotations[s] for s in alone])})" if alone else "")
                         + "; give globs that match the same names, and the raw the same pictures")
    paired = [annotations[_stem(u)[0]] for u in pictures]
    if classes is None:
        raise ValueError("params.classes is needed for a label: the labels of the shapes to draw, in id order. "
                         f"The labels of {paired[0]} are {_offered(_labelme(files.read(paired[0]), paired[0])[1])}"
                         "; other files may hold more. A label whose shapes this array does not draw goes in "
                         "params.leave_out")
    both = [c for c in classes if c in (leave_out or [])]
    if both:
        raise ValueError(f"{both} are in both params.classes and params.leave_out")
    sizes = None if canvas is not None else _measure(files, pictures, False)
    return _Shapes(files, pictures, _canvas(canvas, sizes), sizes, paired, mode or "instance", classes,
                   leave_out or [])


def _canvas(canvas: list[int] | None, sizes: list[Size] | None) -> Size:
    """The canvas the binding gives, else the largest height and the largest width among the pictures."""
    if canvas is not None:
        return canvas[0], canvas[1]
    return max(h for h, _ in sizes), max(w for _, w in sizes)
