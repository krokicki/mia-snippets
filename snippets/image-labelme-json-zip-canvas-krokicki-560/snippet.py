"""Pictures of differing height and width in one zip, each with a LabelMe annotation `<stem>.json` beside it, read
as two arrays on one canvas: the pictures (`zcyx`, uint8, R, G, B as c) and, with `params.ids`, their LabelMe
shapes painted as ids (`zyx`, uint16). One picture per z plane, the members `params.glob` matches sorted by name.

A picture is a PNG, a JPEG or a TIFF by its first bytes, never by its name. An array has one shape, so every
plane is `params.canvas` (height, width): a picture's pixels sit unchanged in the centre of its plane, the rest of
the plane is 0, and the picture's shapes are painted where the picture sits. Nothing is cropped or resampled.

`polygon` and `circle` shapes are filled over the pixels whose centres lie inside them, the larger first. A JSON
that states another `imageHeight` x `imageWidth` than its picture has raises, or with `params.rescale` has its
points scaled onto the picture (the picture is the annotated one, resized). `open_array` reads the zip's directory
only. When `canvas` is missing it reads the pictures' headers instead, when `classes` is missing the JSONs, and
raises with what they hold.
"""
import json
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from zipfile import ZipFile

import imagecodecs
import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
TIFF = (b"II*\x00", b"MM\x00*")
PNG_KINDS = {0: "grey", 2: "RGB", 4: "grey+alpha", 6: "RGBA"}      # the IHDR colour types read; 3 is a palette
HEAD = 1 << 16      # bytes of a JPEG read first when only its header is wanted
LISTED = 12         # folders, files or labels an error lists
ID_MODES = ("instance", "semantic")
FILLED = ("polygon", "circle")

# a shape ready to paint, in its picture's pixel coordinates: (number in its file, label, kind, geometry, area).
# polygon: (N, 2) float64 of x, y; circle: (centre x, centre y, radius along x, radius along y)
Shape = tuple[int, str, str, np.ndarray, float]


# ---------------------------------------------------------------- pictures

def _png_header(data: bytes, name: str) -> tuple[int, int]:
    """(height, width) of the PNG whose first bytes are `data`; raises on a PNG this snippet does not read."""
    if len(data) < 29 or data[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG cut short or without an IHDR chunk")
    width, height, depth, kind = struct.unpack(">IIBB", data[16:26])
    if depth != 8 or kind not in PNG_KINDS:
        what = "a palette" if kind == 3 else PNG_KINDS.get(kind, f"colour type {kind}")
        raise ValueError(f"{name}: a {depth}-bit {what} PNG; this snippet reads 8-bit grey, grey+alpha, RGB and "
                         "RGBA PNGs only")
    return height, width


def _jpeg_header(data: bytes) -> tuple[int, int] | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _tiff_page(data: bytes, name: str) -> tuple[tifffile.TiffFile, tifffile.TiffPage]:
    """The one page of the TIFF in `data`, checked to be what `_decode` reads: 8-bit, grey (Y, X), RGB (Y, X, 3)
    or RGB with one further sample (Y, X, 4)."""
    try:
        tif = tifffile.TiffFile(BytesIO(data))
    except Exception as e:      # tifffile raises its own error types on a damaged file
        raise ValueError(f"{name}: starts as a TIFF but is not a readable one ({e})") from None
    page = tif.pages[0]
    grey = page.photometric == tifffile.PHOTOMETRIC.MINISBLACK and page.ndim == 2
    rgb = page.photometric == tifffile.PHOTOMETRIC.RGB and page.ndim == 3 and page.shape[2] in (3, 4)
    if len(tif.pages) != 1 or page.dtype != np.uint8 or not (grey or rgb):
        raise ValueError(f"{name}: a TIFF of {len(tif.pages)} page(s), the first {page.dtype} {page.shape} "
                         f"{page.photometric.name}; this snippet reads a one-page 8-bit TIFF, grey (Y, X) or RGB "
                         "(Y, X, 3 or 4) with the samples of a pixel together")
    return tif, page


def _header(z: ZipFile, url: str, member: str) -> tuple[int, int]:
    """(height, width) of a picture from its header. The first bytes of a PNG or a JPEG are inflated, not the
    member; a TIFF's directory may lie anywhere, so that member is read whole."""
    name = f"{url}::{member}"
    with z.open(member) as f:
        data = f.read(32)       # a PNG's signature and IHDR
        if data[:8] == PNG:
            return _png_header(data, name)
        if data[:4] in TIFF:
            return _tiff_page(data + f.read(), name)[1].shape[:2]
        if data[:3] != JPEG:
            raise ValueError(f"{name} is neither a PNG, a JPEG nor a TIFF (starts {data[:8]!r})")
        data += f.read(HEAD)    # a JPEG's frame header follows its metadata segments
        try:
            size = _jpeg_header(data)
            if size is None:    # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                size = _jpeg_header(data + f.read())
        except (ValueError, struct.error) as e:
            raise ValueError(f"{name}: not a readable JPEG header ({e})") from None
    if size is None:
        raise ValueError(f"{name}: a JPEG without a frame header")
    return size


def _decode(data: bytes, name: str) -> np.ndarray:
    """The picture in `data` as uint8 (Y, X, 3) RGB, told to be a PNG, a JPEG or a TIFF by its first bytes. A grey
    picture is R = G = B; a fourth sample (alpha) is dropped only when it is 255 everywhere."""
    if data[:8] == PNG:
        _png_header(data, name)
        a, what = np.asarray(imagecodecs.png_decode(data)), "PNG"
    elif data[:3] == JPEG:
        a, what = np.asarray(imagecodecs.jpeg_decode(data)), "JPEG"
    elif data[:4] in TIFF:
        a, what = _tiff_page(data, name)[1].asarray(), "TIFF"
    else:
        raise ValueError(f"{name} is neither a PNG, a JPEG nor a TIFF (starts {data[:8]!r})")
    if what != "JPEG" and a.ndim == 3 and a.shape[2] in (2, 4):     # grey+alpha, RGBA, RGB and one more sample
        low = int(a[:, :, -1].min())
        if low != 255:
            raise ValueError(f"{name}: the {what}'s last sample (alpha) is not 255 everywhere (its minimum is "
                             f"{low}), so it says something about the pixels; this snippet drops only one that "
                             "is fully opaque")
        a = a[:, :, 0] if a.shape[2] == 2 else a[:, :, :3]
    if a.dtype != np.uint8 or a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{name}: the {what} decoded as {a.dtype} {a.shape}; this snippet reads 8-bit grey "
                         "(Y, X) and three-sample (Y, X, 3) pictures only")
    if a.ndim == 2:                                 # grey: the same value in R, G and B
        a = np.repeat(a[:, :, None], 3, axis=2)
    return a


# ---------------------------------------------------------------- LabelMe shapes

def _document(data: bytes, name: str) -> tuple[tuple[int, int], list[dict]]:
    """(imageHeight, imageWidth) and the shapes of a LabelMe file, each an object with a label, in file order."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{name}: not a JSON file ({e}): starts {data[:8]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{name}: a JSON file without a shapes list, not a LabelMe annotation")
    size = []
    for key in ("imageHeight", "imageWidth"):
        v = doc.get(key)
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ValueError(f"{name}: {key} is {v!r}, not an image size in pixels")
        size.append(v)
    for n, s in enumerate(doc["shapes"], 1):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            raise ValueError(f"{name}: shape {n} is not an object with a label")
    if len(doc["shapes"]) > 65535:
        raise ValueError(f"{name}: {len(doc['shapes'])} shapes exceed uint16 ids")
    return (size[0], size[1]), doc["shapes"]


def _kind(s: dict) -> str:
    return str(s.get("shape_type", "polygon"))      # files older than shape_type hold polygons


def _counted(c: Counter) -> str:
    return ", ".join(f"{k!r} ({n})" for k, n in c.most_common())


def _points(s: dict, n: int, least: int, exactly: bool, name: str) -> np.ndarray:
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError):
        pts = np.zeros(0)
    if (pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < least or (exactly and len(pts) != least)
            or not np.isfinite(pts).all()):
        want = ("a circle of 2 finite x, y points (its centre and a point on its rim)" if exactly else
                f"a polygon of {least} or more finite x, y points")
        raise ValueError(f"{name}: shape {n} ({s['label']!r}) is not {want}")
    return pts


def _polygon_area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _in_polygon(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed polygon, by the even-odd rule. A centre exactly on an edge is inside when the polygon is
    on its right (or below it)."""
    xa, ya = pts[:, 0], pts[:, 1]
    xb, yb = np.roll(xa, -1), np.roll(ya, -1)
    # an edge crosses the centre line of row r when min(ya, yb) <= r + 0.5 < max(ya, yb); a horizontal one never
    lo = np.clip(np.ceil(np.minimum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    hi = np.clip(np.ceil(np.maximum(ya, yb) - 0.5), y0, y1).astype(np.int64)
    count = hi - lo
    e = np.repeat(np.arange(len(pts)), count)                           # the edge of each crossing
    r = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count) + lo[e]     # and its row
    xc = xa[e] + (r + 0.5 - ya[e]) * (xb[e] - xa[e]) / (yb[e] - ya[e])
    first = np.clip(np.ceil(xc - 0.5), x0, x1).astype(np.int64) - x0    # first pixel centre at or right of it
    toggles = np.zeros((y1 - y0, x1 - x0 + 1), np.uint8)                # parity survives uint8 wrap-around
    np.add.at(toggles, (r - y0, first), 1)
    return (np.cumsum(toggles[:, :-1], axis=1, dtype=np.uint8) & 1).astype(bool)


def _in_circle(c: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels whose centres lie in or on the circle (an ellipse along the axes when
    the file's points were scaled differently in x and y)."""
    cx, cy, rx, ry = (float(v) for v in c)
    dy = (np.arange(y0, y1) + 0.5 - cy) / ry
    dx = (np.arange(x0, x1) + 0.5 - cx) / rx
    return dy[:, None] ** 2 + dx[None, :] ** 2 <= 1.0


def _window(key: int | slice, n: int) -> tuple[int, int, int | slice]:
    """An index or slice along an axis of length n as the pixels [lo, hi) it spans and the key within them."""
    if not isinstance(key, slice):
        i = range(n)[key]                   # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[key]
    if len(r) == 0:
        return 0, 0, slice(0, 0)
    return min(r[0], r[-1]), max(r[0], r[-1]) + 1, slice(None, None, r.step)


# ---------------------------------------------------------------- the two arrays

class _Canvas:
    """What both arrays share: the zip, its pictures in plane order and the canvas each is centred on."""
    access = "plane"            # one file per z plane: any y/x region costs that plane's whole file
    voxel_size_nm = None        # neither the pictures' print densities nor a LabelMe file give a pixel size

    def __init__(self, z: ZipFile, url: str, members: list[str], canvas: tuple[int, int]):
        self._z, self._url, self._members, self._canvas = z, url, members, canvas
        self._last: tuple[int, object] | None = None    # the last plane decoded or parsed

    def _placed(self, k: int, h: int, w: int) -> tuple[int, int]:
        """The row and column of the canvas where the first pixel of picture k (h x w) sits."""
        H, W = self._canvas
        if h > H or w > W:
            raise ValueError(f"{self._url}::{self._members[k]}: the picture is {h}x{w} (height x width), larger "
                             f"than params.canvas {H}x{W}; nothing is cropped, so give a canvas that holds the "
                             "largest picture of the array (leave params.canvas out and open reads every "
                             "picture's header and names it)")
        return (H - h) // 2, (W - w) // 2

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._part(range(len(self._members))[z], region)     # IndexError when out of range, like numpy
        planes = [self._part(k, region) for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])
            return np.empty((0, *np.empty(self.shape[1:], bool)[idx].shape), self.dtype)
        return np.stack(planes)


class _Pictures(_Canvas):
    axes = "zcyx"
    dtype = np.dtype(np.uint8)

    def __init__(self, z: ZipFile, url: str, members: list[str], canvas: tuple[int, int]):
        super().__init__(z, url, members, canvas)
        self.shape = (len(members), 3, *canvas)

    def _part(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The asked part of plane k: picture k as (3, Y, X) in the centre of a canvas of zeros."""
        if self._last is None or self._last[0] != k:
            member = self._members[k]
            img = _decode(self._z.read(member), f"{self._url}::{member}")   # zipfile checks the member's CRC
            h, w = img.shape[:2]
            y, x = self._placed(k, h, w)
            plane = np.zeros(self.shape[1:], self.dtype)
            plane[:, y:y + h, x:x + w] = np.moveaxis(img, 2, 0)
            self._last = (k, plane)
        return self._last[1][tuple(region.get(a, slice(None)) for a in "cyx")]


class _Labels(_Canvas):
    axes = "zyx"
    dtype = np.dtype(np.uint16)

    def __init__(self, z: ZipFile, url: str, members: list[str], canvas: tuple[int, int], jsons: list[str],
                 mode: str, class_of: dict[str, int], skip: set[str], rescale: bool):
        super().__init__(z, url, members, canvas)
        self._jsons, self._mode, self._class_of, self._skip, self._rescale = jsons, mode, class_of, skip, rescale
        self.shape = (len(members), *canvas)

    def _shapes(self, k: int) -> tuple[tuple[int, int, int, int], list[Shape]]:
        """Picture k's rectangle on the canvas (y0, y1, x0, x1) and its painted shapes in the picture's own
        coordinates (so a picture's ids do not depend on the canvas), the largest first."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name = f"{self._url}::{self._jsons[k]}"
        (sh, sw), shapes = _document(self._z.read(self._jsons[k]), name)
        h, w = _header(self._z, self._url, self._members[k])
        oy, ox = self._placed(k, h, w)
        if (sh, sw) != (h, w) and not self._rescale:
            raise ValueError(f"{name}: states imageHeight x imageWidth {sh}x{sw}, but its picture "
                             f"{self._members[k]} is {h}x{w}: the shapes were drawn on another grid. Where the "
                             "picture is the annotated one resized as a whole, params.rescale: true scales the "
                             f"points onto it (here by {h}/{sh} in y and {w}/{sw} in x); otherwise leave the file "
                             "out of params.glob")
        sy, sx = h / sh, w / sw                         # 1.0 where the JSON states the picture's own size
        labels, kinds = Counter(s["label"] for s in shapes), Counter(_kind(s) for s in shapes)
        out: list[Shape] = []
        for n, s in enumerate(shapes, 1):
            label, kind = s["label"], _kind(s)
            if label not in self._class_of and label not in self._skip:
                raise ValueError(f"{name}: label {label!r} is in neither params.classes nor params.skip; the "
                                 f"file's labels (with their shapes): {_counted(labels)}")
            if kind not in FILLED:
                raise ValueError(f"{name}: shape {n} ({label!r}) is a {kind!r}; this snippet fills 'polygon' and "
                                 f"'circle' shapes only. The file's shape types: {_counted(kinds)}")
            if label in self._skip:
                continue
            if self._mode == "instance" and s.get("group_id") is not None:
                raise ValueError(f"{name}: shape {n} ({label!r}) has group_id {s['group_id']!r}: shapes grouped "
                                 "into one instance are not read with ids: instance")
            if kind == "polygon":
                pts = _points(s, n, 3, False, name) * (sx, sy)
                out.append((n, label, kind, pts, _polygon_area(pts)))
            else:       # a circle: its centre, then a point on its rim
                (cx, cy), (px, py) = _points(s, n, 2, True, name)
                r = float(np.hypot(px - cx, py - cy))
                if r > 0:       # a circle of radius 0 holds no pixel centre
                    out.append((n, label, kind, np.array([cx * sx, cy * sy, r * sx, r * sy]),
                                float(np.pi * r * r * sx * sy)))
        out.sort(key=lambda shape: -shape[4])           # stable: file order breaks ties
        self._last = (k, ((oy, oy + h, ox, ox + w), out))
        return self._last[1]

    def _part(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The asked part of plane k: the shapes filled largest first, so the smaller of two that overlap is on
        top. instance: the shape's 1-based number in its file; semantic: its class's 1-based position in
        `classes`. 0 is background, and everything outside the picture."""
        (H, W), ((py0, py1, px0, px1), shapes) = self._canvas, self._shapes(k)
        y0, y1, yk = _window(region.get("y", slice(None)), H)
        x0, x1, xk = _window(region.get("x", slice(None)), W)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        # the asked rows and columns that lie in the picture, in the picture's coordinates
        cy0, cy1, cx0, cx1 = max(y0, py0) - py0, min(y1, py1) - py0, max(x0, px0) - px0, min(x1, px1) - px0
        if cy0 < cy1 and cx0 < cx1:
            part = out[cy0 + py0 - y0:cy1 + py0 - y0, cx0 + px0 - x0:cx1 + px0 - x0]
            for n, label, kind, geo, _ in shapes:
                if kind == "polygon":
                    (ax0, ay0), (ax1, ay1) = geo.min(axis=0), geo.max(axis=0)
                else:
                    ax0, ay0, ax1, ay1 = geo[0] - geo[2], geo[1] - geo[3], geo[0] + geo[2], geo[1] + geo[3]
                by0, by1 = int(np.clip(np.floor(ay0), cy0, cy1)), int(np.clip(np.ceil(ay1), cy0, cy1))
                bx0, bx1 = int(np.clip(np.floor(ax0), cx0, cx1)), int(np.clip(np.ceil(ax1), cx0, cx1))
                if by0 >= by1 or bx0 >= bx1:
                    continue            # the shape does not reach the asked region
                inside = (_in_polygon if kind == "polygon" else _in_circle)(geo, by0, by1, bx0, bx1)
                part[by0 - cy0:by1 - cy0, bx0 - cx0:bx1 - cx0][inside] = n if self._mode == "instance" \
                    else self._class_of[label]
        return out[yk, xk]


# ---------------------------------------------------------------- what the zip offers

def _open_zip(url: str, io: IO) -> ZipFile:
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:          # a server without Range: the zip is staged whole
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            found.setdefault(folder + "/" if folder else "(top level)", Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _some(names: list[str]) -> str:
    return ", ".join(names[:LISTED]) + (f" and {len(names) - LISTED} more" if len(names) > LISTED else "")


def _measured(z: ZipFile, url: str, members: list[str]) -> str:
    """What the pictures offer `canvas`: the largest height and the largest width among their headers."""
    sizes = [_header(z, url, m) for m in members]
    n = range(len(members))
    tall, wide = max(n, key=lambda k: sizes[k][0]), max(n, key=lambda k: sizes[k][1])
    low, narrow = min(s[0] for s in sizes), min(s[1] for s in sizes)
    return (f"the {len(members)} pictures matched are {low} to {sizes[tall][0]} high and {narrow} to "
            f"{sizes[wide][1]} wide ({len(set(sizes))} different sizes; the highest is {members[tall]}, "
            f"{sizes[tall][0]}x{sizes[tall][1]}, the widest {members[wide]}, {sizes[wide][0]}x{sizes[wide][1]}), "
            f"so the canvas that holds them all is [{sizes[tall][0]}, {sizes[wide][1]}]")


def _surveyed(z: ZipFile, url: str, members: list[str], jsons: list[str]) -> str:
    """What the annotations offer `classes`, `skip` and `rescale`: every label of every JSON with its shapes,
    files and shape types, the shape types this snippet does not fill, and the JSONs that state another size
    than their picture has."""
    shapes_of: dict[str, Counter] = {}      # label -> shape type -> shapes
    files_of: dict[str, list[str]] = {}     # label -> the JSONs that use it
    sets: Counter = Counter()               # the labels one file uses together -> files
    unfilled: dict[str, list[str]] = {}     # shape type not filled -> the JSONs holding it
    resized, grouped, empty = [], [], []
    for member, js in zip(members, jsons):
        short = js.rpartition("/")[2]
        (sh, sw), shapes = _document(z.read(js), f"{url}::{js}")
        h, w = _header(z, url, member)
        if (sh, sw) != (h, w):
            resized.append(f"{short} {sh}x{sw} for {member.rpartition('/')[2]} {h}x{w}")
        if not shapes:
            empty.append(short)
        if any(s.get("group_id") is not None for s in shapes):
            grouped.append(short)
        for label in sorted({s["label"] for s in shapes}):
            files_of.setdefault(label, []).append(short)
        sets[tuple(sorted({s["label"] for s in shapes}))] += 1
        for s in shapes:
            shapes_of.setdefault(s["label"], Counter())[_kind(s)] += 1
            if _kind(s) not in FILLED and short not in unfilled.setdefault(_kind(s), []):
                unfilled[_kind(s)].append(short)
    order = sorted(shapes_of, key=lambda lb: -sum(shapes_of[lb].values()))
    text = [f"the {len(jsons)} JSONs hold {len(order)} labels: " + "; ".join(
        f"{lb!r} ({', '.join(f'{c} {k}' for k, c in shapes_of[lb].most_common())} in {len(files_of[lb])} files, "
        f"{files_of[lb][0]} to {files_of[lb][-1]})" for lb in order[:4 * LISTED])
        + (f"; and {len(order) - 4 * LISTED} more labels" if len(order) > 4 * LISTED else "")]
    text.append("labels used together in one file: " + "; ".join(
        f"{list(s)} in {c} files" for s, c in sets.most_common(LISTED)))
    for kind, files in unfilled.items():
        text.append(f"{kind!r} shapes, which this snippet does not fill ('polygon' and 'circle' only), are in "
                    f"{_some(files)}: a "
                    "label that has them goes in params.skip or the file out of params.glob")
    if resized:
        text.append(f"{len(resized)} JSONs state another imageHeight x imageWidth than their picture has "
                    f"({_some(resized)}): they need params.rescale: true (the picture is the annotated one resized "
                    "as a whole) or to be left out of params.glob")
    if grouped:
        text.append(f"shapes with a group_id, which ids: instance refuses, are in {_some(grouped)}")
    if empty:
        text.append(f"{len(empty)} JSONs have no shape and give background planes ({_some(empty)})")
    return ". ".join(text)


def _labels_param(value: object, what: str) -> list[list[str]]:
    """`classes` or `skip` as a list of classes, each the list of its labels."""
    ok = isinstance(value, list) and len(value) > 0
    out: list[list[str]] = []
    for entry in value if ok else []:
        names = entry if isinstance(entry, list) else [entry]
        if not names or not all(isinstance(n, str) and n for n in names) or (what == "skip" and names is entry):
            ok = False
        out.append(list(names))
    if not ok:
        raise ValueError(f"params.{what} must be a list of labels" + (
            ", or of lists of labels where one class has several spellings, e.g. [[ABO₃, ABX3], PbI₂]"
            if what == "classes" else "") + f", got {value!r}")
    return out


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, canvas, mode = p.get("glob"), p.get("canvas"), p.get("ids")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'raw/addtrain/*', got {glob!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(_whole(v) for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if mode is not None and mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES} (it selects the label array), got {mode!r}")
    if mode is None and any(k in p for k in ("classes", "skip", "rescale")):
        raise ValueError("params.classes, skip and rescale belong to the label array, which params.ids selects "
                         f"({ID_MODES}); without ids the pictures are read")
    if not isinstance(p.get("rescale", False), bool):
        raise ValueError(f"params.rescale must be true or false, got {p['rescale']!r}")
    classes = _labels_param(p["classes"], "classes") if "classes" in p else None
    skip = [n for names in _labels_param(p["skip"], "skip") for n in names] if "skip" in p else []
    named = [n for names in classes or [] for n in names] + skip
    if len(set(named)) != len(named):
        twice = sorted(n for n, c in Counter(named).items() if c > 1)
        raise ValueError(f"params.classes and params.skip name {twice} more than once; a label has one class or "
                         "is skipped")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError(f"the urls must be one zip's url (the pictures inside it are params.glob), got "
                         f"{list(src.urls)}")
    url = src.urls[0]
    z = _open_zip(url, io)
    files = {n for n in z.namelist() if not n.endswith("/")}
    # a member named *.json is an annotation, never a picture
    members = sorted(n for n in files if fnmatchcase(n, glob or "") and not n.lower().endswith(".json"))
    if not members:
        what = f"no picture in {url} matches {glob!r}" if glob else "params.glob is missing"
        raise ValueError(f"{what}; give params.glob a pattern over the member names, anchored at the folder of "
                         f"the pictures, such as '<folder>/*' (members named *.json are annotations and never "
                         f"pictures). {url} holds: {_folders(z)}")
    if canvas is None:
        raise ValueError(f"params.canvas is missing: {_measured(z, url, members)}. Give that as params.canvas; "
                         "open then reads no picture")
    if mode is None:
        return _Pictures(z, url, members, (canvas[0], canvas[1]))
    jsons = [m.rpartition(".")[0] + ".json" if "." in m.rpartition("/")[2] else m + ".json" for m in members]
    missing = [m for m, js in zip(members, jsons) if js not in files]
    if missing:
        raise ValueError(f"{len(missing)} of the {len(members)} pictures params.glob matches have no annotation "
                         f"<stem>.json beside them in {url}: {_some(missing)}. Whether such a picture has no "
                         "object or was not annotated is not said, so give a glob for the annotated pictures")
    if len(set(jsons)) != len(jsons):
        twice = sorted(js for js, c in Counter(jsons).items() if c > 1)
        raise ValueError(f"pictures of one stem share an annotation ({_some(twice)}): the JSON belongs to one "
                         "picture, so give a glob that matches one picture per stem")
    if classes is None:
        raise ValueError(f"params.classes is missing: {_surveyed(z, url, members, jsons)}. Give params.classes "
                         "the labels to paint, in class id order (a class with several spellings as a list of "
                         "them), and params.skip the labels left out; every label must be in one of the two")
    class_of = {n: i for i, names in enumerate(classes, 1) for n in names}
    return _Labels(z, url, members, (canvas[0], canvas[1]), jsons, mode, class_of, set(skip),
                   bool(p.get("rescale", False)))
