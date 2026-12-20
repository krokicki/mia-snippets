"""LabelMe JSON annotations (one `<stem>.json` beside each image, as the labelme tool saves them) of images that
differ in height and width, members of a zip: the polygons and rectangles of each file filled as label ids, one
file per z plane (`zyx`, uint16), on the plane the image has in the raw array of a canvas or sizes snippet.

Each url names one zip and `params.glob` picks the **images** in it, exactly as the raw's snippet is bound
(jpeg-png-zip-sizes-glob-i565, jpeg-zip-colour-canvas-glob-i726): the planes are the matched images sorted by
member name, and plane i is filled from the JSON that has image i's name with the extension `.json`. So the
label's planes are the raw's by construction, whatever the names are. Which images an array holds, and the shape
of its planes, are chosen as in those snippets and from the images' own headers:

- `params.size` [height, width]: the images of exactly that size, each plane exactly its image's grid;
- `params.canvas` [height, width]: every image, its shapes moved with it to the centre of the plane, at row
  (height - h) // 2 and column (width - w) // 2, with 0 around; `skip_larger` leaves out the images that do not
  fit, `skip_fitting` those that fit a smaller size.

A LabelMe file draws on the grid `imageHeight` x `imageWidth`. When a plane is read, that grid must be the size
the image's header states, and a JPEG must carry no EXIF orientation other than 1: labelme draws on the turned
picture, and the raw snippets give the pixels as stored.

`open_array` reads each zip's directory, and the header of every matched image unless `canvas` alone chooses the
planes; it parses no JSON. `read` parses the JSON of a plane it is asked for and paints only the region asked.
"""
import json
import struct
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ID_MODES = ("instance", "semantic")
KINDS = ("polygon", "rectangle")    # the shape_type values that enclose an area this snippet fills
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16      # bytes of a JPEG read first for its header
LISTED = 12         # folders, sizes or names an error lists

Size = tuple[int, int]                      # (height, width)
Shape = tuple[str, np.ndarray]              # label, outline as (N, 2) float64 of x, y in image pixel coordinates
File = tuple[ZipFile, str, str, str]        # (open zip, its url, image member, JSON member): one z plane


def _name(f: File, json_member: bool = False) -> str:
    return f"{f[1]}::{f[3] if json_member else f[2]}"


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of an EXIF block (the TIFF structure after `Exif\\0\\0`), or None."""
    try:
        e = {b"II": "<", b"MM": ">"}[exif[:2]]
        at = struct.unpack(e + "I", exif[4:8])[0]
        for k in range(struct.unpack(e + "H", exif[at:at + 2])[0]):
            tag, kind, _ = struct.unpack(e + "HHI", exif[at + 2 + 12 * k:at + 10 + 12 * k])
            if tag == 0x0112 and kind == 3:
                return struct.unpack(e + "H", exif[at + 10 + 12 * k:at + 12 + 12 * k])[0]
    except (KeyError, struct.error):
        pass                        # a block that cannot be read states no orientation
    return None


def _jpeg_header(data: bytes) -> tuple[Size, int | None] | None:
    """((height, width), EXIF orientation or None) from the segments up to the frame header (SOFn) of the JPEG
    whose first bytes are `data`; None when the frame header lies past them."""
    i, turned = 2, None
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
            return (height, width), turned
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            end = i + 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\0\0":
                if end > len(data):
                    return None
                found = _orientation(data[i + 10:end])
                turned = found if turned is None else turned
            i = end
    return None


def _header(f: File) -> tuple[Size, int | None]:
    """((height, width), EXIF orientation or None) of image `f` from its header: a PNG's IHDR, a JPEG's segments
    up to its frame header. The first bytes of the member are inflated, not the member."""
    with f[0].open(f[2]) as member:
        data = member.read(32)
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{_name(f)}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            return (height, width), None        # a PNG's orientation (an eXIf chunk) is not read: labelme writes none
        if data[:3] != JPEG:
            raise ValueError(f"{_name(f)} is neither a JPEG nor a PNG (starts {data[:8]!r}); params.glob picks the "
                             "images, as the raw's glob does, not the JSON files")
        data += member.read(HEAD)
        try:
            found = _jpeg_header(data)
            if found is None:       # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                found = _jpeg_header(data + member.read())
        except (ValueError, struct.error) as e:
            raise ValueError(f"{_name(f)}: not a readable JPEG header ({e})") from None
    if found is None or 0 in found[0]:
        raise ValueError(f"{_name(f)}: a JPEG without a frame header that states its size")
    return found


def _number(doc: dict, key: str, name: str) -> int:
    value = doc.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name}: {key} is {value!r}, not an image size in pixels")
    return value


def _outline(s: dict, kind: str, where: str) -> np.ndarray:
    """The closed outline of a polygon or rectangle shape as (N, 2) x, y points."""
    try:
        pts = np.asarray(s.get("points"), dtype=np.float64)
    except (TypeError, ValueError):
        pts = np.zeros(0)
    good = pts.ndim == 2 and pts.shape[1] == 2 and bool(np.isfinite(pts).all())
    if kind == "polygon":
        if not good or len(pts) < 3:
            raise ValueError(f"{where} is not a polygon of 3 or more finite x, y points")
        return pts
    if not good or len(pts) != 2:
        raise ValueError(f"{where} is not a rectangle of 2 finite x, y corners")
    (xa, ya), (xb, yb) = pts.min(axis=0), pts.max(axis=0)       # the two corners are opposite ones, in any order
    if xa == xb or ya == yb:
        raise ValueError(f"{where} is a rectangle without area: its corners are {pts.tolist()}")
    return np.array([[xa, ya], [xb, ya], [xb, yb], [xa, yb]])


def _labelme(data: bytes, mode: str, name: str) -> tuple[Size, list[Shape]]:
    """(imageHeight, imageWidth) and the outlines of a LabelMe file's shapes, in file order."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{name}: not a JSON file ({e}): starts {data[:4]!r}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("shapes"), list):
        raise ValueError(f"{name}: a JSON file without a shapes list, not a LabelMe annotation")
    grid = (_number(doc, "imageHeight", name), _number(doc, "imageWidth", name))
    shapes = []
    for n, s in enumerate(doc["shapes"], 1):
        if not isinstance(s, dict) or not isinstance(s.get("label"), str):
            raise ValueError(f"{name}: shape {n} is not an object with a label")
        label, kind = s["label"], s.get("shape_type") or "polygon"  # files older than shape_type hold polygons
        where = f"{name}: shape {n} ({label!r})"
        if kind not in KINDS:
            raise ValueError(f"{where} is a {kind!r}; this snippet fills the shape types {KINDS} only")
        if mode == "instance" and s.get("group_id") is not None:
            raise ValueError(f"{where} has group_id {s['group_id']!r}: shapes grouped into one instance are not "
                             "read with ids: instance")
        shapes.append((label, _outline(s, kind, where)))
    if len(shapes) > 65535:
        raise ValueError(f"{name}: {len(shapes)} shapes exceed uint16 ids")
    return grid, shapes


def _area(pts: np.ndarray) -> float:
    x, y = pts[:, 0], pts[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _inside(pts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """bool (y1 - y0, x1 - x0): the pixels of rows y0..y1 and columns x0..x1 whose centres (x + 0.5, y + 0.5) lie
    inside the closed outline, by the even-odd rule. A centre exactly on an edge is inside when the outline's
    inside is on its right (or below it)."""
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
    """One LabelMe file per z plane, its shapes filled on the image's grid, which is the plane (`size`, or a set
    of one size) or lies in the centre of it (`canvas`)."""
    axes = "zyx"
    dtype = np.dtype("uint16")
    access = "plane"            # a y/x region costs its plane's JSON, which is parsed whole
    voxel_size_nm = None        # a LabelMe file has no pixel size

    def __init__(self, files: list[File], headers: dict[int, tuple[Size, int | None]], plane: Size,
                 mode: str, classes: list[str] | None):
        self._files, self._headers, self._plane = files, headers, plane
        self._mode, self._classes = mode, classes
        self.shape = (len(files), *plane)
        self._last: tuple[int, list[Shape]] | None = None       # the last parsed file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(axis, slice(None)) for axis in self.axes)
        if not isinstance(z, slice):
            return self._paint(range(len(self._files))[z], y, x)    # IndexError when out of range, like numpy
        planes = [self._paint(k, y, x) for k in range(len(self._files))[z]]
        if not planes:          # an empty z range, as numpy
            return np.zeros((0, *np.broadcast_to(np.uint16(0), self._plane)[y, x].shape), self.dtype)
        return np.stack(planes)

    def _grid(self, k: int) -> Size:
        """The (height, width) of image k as its header states it, checked for what would put labelme's
        coordinates on other pixels than the raw's: an EXIF orientation, and a size the plane does not hold."""
        f = self._files[k]
        if k not in self._headers:      # canvas alone: the headers were not read at open
            self._headers[k] = _header(f)
        (h, w), turned = self._headers[k]
        if turned not in (None, 1):
            raise ValueError(f"{_name(f)}: the JPEG has EXIF orientation {turned}. labelme turns such a picture "
                             "before it is annotated, so the shapes of its JSON are in the turned picture's "
                             "coordinates, and a raw snippet that gives the pixels as stored shows another "
                             "picture under them; this snippet does not turn shapes back")
        H, W = self._plane
        if h > H or w > W:
            raise ValueError(f"{_name(f)}: the image is {h}x{w} (height x width), larger than params.canvas "
                             f"{H}x{W}; nothing is cropped, so give the raw's canvas, which holds the largest "
                             "image of the array (leave params.canvas out and open reads every image's header and "
                             "names it), or skip_larger: true where the raw leaves such images out")
        return h, w

    def _shapes(self, k: int, grid: Size) -> list[Shape]:
        """The outlines of plane k's JSON, checked against its image's size and against `classes`."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._files[k]
        name = _name(f, True)
        stated, shapes = _labelme(f[0].read(f[3]), self._mode, name)   # zipfile inflates and checks the CRC
        if stated != grid:
            raise ValueError(f"{name}: imageHeight x imageWidth is {stated[0]}x{stated[1]}, but the image beside "
                             f"it, {f[2]}, is {grid[0]}x{grid[1]} (height x width) by its header; the shapes are "
                             "not in that image's pixel coordinates"
                             + (" (the two are swapped: the picture was turned when it was annotated)"
                                if stated == grid[::-1] else ""))
        labels = sorted({label for label, _ in shapes})
        if self._classes is None and self._mode == "semantic":
            raise ValueError("params.ids semantic needs params.classes (the shape labels, in class id order); "
                             f"the labels of {name} are {labels}, other files may hold more")
        if self._classes is not None:
            for label in labels:
                if label not in self._classes:
                    raise ValueError(f"{name}: label {label!r} is not in params.classes {self._classes}; the "
                                     f"labels of this file are {labels}")
        self._last = (k, shapes)
        return shapes

    def _paint(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        """The asked part of plane k: shapes filled largest first, so the smaller of two that overlap is on top
        (file order breaks ties). instance: 1-based shape number in the file; semantic: 1-based index of the
        shape's label in `classes`. 0 is background and the canvas around the image."""
        (H, W), (h, w) = self._plane, self._grid(k)
        top, left = (H - h) // 2, (W - w) // 2          # 0 where the plane is the image
        y0, y1, yk = _window(y, H)
        x0, x1, xk = _window(x, W)
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        # the asked rows and columns that lie on the image, in the image's own coordinates
        iy0, iy1 = max(y0 - top, 0), min(y1 - top, h)
        ix0, ix1 = max(x0 - left, 0), min(x1 - left, w)
        if iy0 >= iy1 or ix0 >= ix1:
            return out[yk, xk]          # the region lies on the canvas around the image: no JSON is read
        shapes = self._shapes(k, (h, w))
        part = out[iy0 + top - y0:iy1 + top - y0, ix0 + left - x0:ix1 + left - x0]
        for i in sorted(range(len(shapes)), key=lambda i: -_area(shapes[i][1])):
            label, pts = shapes[i]
            (px0, py0), (px1, py1) = pts.min(axis=0), pts.max(axis=0)
            by0, by1 = int(np.clip(np.floor(py0), iy0, iy1)), int(np.clip(np.ceil(py1), iy0, iy1))
            bx0, bx1 = int(np.clip(np.floor(px0), ix0, ix1)), int(np.clip(np.ceil(px1), ix0, ix1))
            if by0 >= by1 or bx0 >= bx1:
                continue                # the shape does not reach the asked region
            value = i + 1 if self._mode == "instance" else self._classes.index(label) + 1
            part[by0 - iy0:by1 - iy0, bx0 - ix0:bx1 - ix0][_inside(pts, by0, by1, bx0, bx1)] = value
        return out[yk, xk]


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range)."""
    if staged:
        return ZipFile(io.fetch(url))
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first."""
    found: dict[str, Counter] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            found.setdefault(folder + "/" if folder else "(top level)", Counter())[
                "." + file.rpartition(".")[2] if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the images' names and are not images
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(6))})" for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _offered(files: list[File], sizes: list[Size]) -> str:
    """What the images offer `size` and `canvas`: each size with its number of files, the most frequent first,
    and the canvas that holds them all with the share of it that would be around the images."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for f, s in zip(files, sizes):
        first.setdefault(s, f[2])
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order[:LISTED])
    if len(order) > LISTED:
        listed += f"; and {len(order) - LISTED} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(files)} images have {len(order)} different sizes [height, width]: {listed}. The canvas "
            f"that holds them all is [{H}, {W}], of which {fill:.0%} would be around the images")


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, size, canvas, staged = p.get("glob"), p.get("size"), p.get("canvas"), p.get("staged", False)
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    mode, classes = p.get("ids", "instance"), p.get("classes")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be the member name pattern of the images, as the raw's, such as "
                         f"'set/images/*.jpg', got {glob!r}")
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if _pair(skip_fitting):
        skip_fitting = [skip_fitting]
    if skip_fitting is not None and not (isinstance(skip_fitting, list) and skip_fitting
                                         and all(_pair(s) for s in skip_fitting)):
        raise ValueError("params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes [[height, width], ...], got {p.get('skip_fitting')!r}")
    for key, value in (("skip_larger", skip_larger), ("staged", staged)):
        if not isinstance(value, bool):
            raise ValueError(f"params.{key} must be true or false, got {value!r}")
    if size is not None and (canvas is not None or skip_larger or skip_fitting is not None):
        raise ValueError(f"params.size {size} is given together with canvas, skip_larger or skip_fitting: an array "
                         "is the images of one size as they are (size), or the images on a canvas (canvas, with "
                         "skip_larger and skip_fitting), not both; give what the raw's binding gives")
    if canvas is None and (skip_larger or skip_fitting is not None):
        raise ValueError("params.skip_larger and params.skip_fitting choose the images of a canvas: give "
                         "params.canvas, the raw's, with them")
    if mode not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {mode!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct labels, got {classes!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images and their JSON files (at most one "
                             "'::'); the pattern for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls:
        raise ValueError("the urls match no zip")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")

    files: list[File] = []
    for url in urls:
        z = _open_zip(url, io, staged)
        members = {n for n in z.namelist() if not n.endswith("/")}
        names = sorted(n for n in members if fnmatchcase(n, glob or ""))
        if not names:
            what = f"no member of {url} matches params.glob {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give the raw's glob: the pattern of the image members, anchored at their "
                             f"folder, such as '<folder>/*.jpg' (each image's annotation is the member of the "
                             f"same name with the extension .json). {url} holds: {_folders(z)}")
        if any(n.lower().endswith(".json") for n in names):
            raise ValueError(f"params.glob {glob!r} matches {sum(n.lower().endswith('.json') for n in names)} "
                             f".json members of {url}, e.g. {next(n for n in names if n.lower().endswith('.json'))}"
                             "; it picks the images, as the raw's glob does, and each image's annotation is found "
                             f"by its name. {url} holds: {_folders(z)}")
        pairs = [(n, n.rpartition(".")[0] + ".json" if "." in n.rpartition("/")[2] else n + ".json") for n in names]
        without = [n for n, j in pairs if j not in members]
        if without:
            raise ValueError(f"{len(without)} of the {len(names)} images that params.glob {glob!r} matches in {url} "
                             f"have no LabelMe file <name without extension>.json beside them: "
                             f"{', '.join(without[:LISTED])}{', ...' if len(without) > LISTED else ''}. An image "
                             "without annotations is not read as an empty plane: bind a glob, for the raw and for "
                             f"this label, that matches annotated images only. {url} holds: {_folders(z)}")
        files += [(z, url, n, j) for n, j in pairs]

    if canvas is not None and not skip_larger and skip_fitting is None:
        return _Planes(files, {}, (canvas[0], canvas[1]), mode, classes)   # every image: no header is needed to choose
    headers = [_header(f) for f in files]
    sizes = [h[0] for h in headers]

    def keep(chosen: list[int], plane: Size) -> Array:
        return _Planes([files[k] for k in chosen], {n: headers[k] for n, k in enumerate(chosen)}, plane, mode,
                       classes)

    if canvas is None and size is None:
        if len(set(sizes)) == 1:        # one size: the array is every image's grid as it is
            return keep(list(range(len(files))), sizes[0])
        raise ValueError(f"the images differ in size and an array has one shape: {_offered(files, sizes)}. Give "
                         "this label what the raw's binding gives, so that both hold the same images on the same "
                         "planes: params.size (one array per size), or params.canvas with the raw's skip_larger "
                         "and skip_fitting")
    if size is not None:
        chosen = [k for k, s in enumerate(sizes) if s == (size[0], size[1])]
        if not chosen:
            raise ValueError(f"no matched image has params.size {size}: {_offered(files, sizes)}")
        return keep(chosen, (size[0], size[1]))
    H, W = canvas
    rest = list(range(len(files)))
    left = ""
    if skip_fitting is not None:
        rest = [k for k in rest if not any(sizes[k][0] <= s[0] and sizes[k][1] <= s[1] for s in skip_fitting)]
        fitting = " or ".join(f"{s[0]}x{s[1]}" for s in skip_fitting)
        left = (f" (of the {len(files)} images the glob matches, {len(files) - len(rest)} fit params.skip_fitting "
                f"{fitting} and are left out)")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {fitting}; {_offered(files, sizes)}")
    larger = [k for k in rest if sizes[k][0] > H or sizes[k][1] > W]
    chosen = [k for k in rest if sizes[k][0] <= H and sizes[k][1] <= W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{_name(files[larger[0]])} ({sizes[larger[0]][0]}x{sizes[larger[0]][1]}){left}; "
                         f"{_offered(files, sizes)}. Nothing is cropped: give the raw's canvas, and skip_larger: "
                         "true where the raw leaves the larger images out")
    if not chosen:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}{left}; "
                         f"{_offered(files, sizes)}")
    return keep(chosen, (H, W))
