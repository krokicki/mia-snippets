"""The regions of one VIA (VGG Image Annotator) CSV export that covers many images, painted as label planes on
the images of the same zip: one image per z plane (`zyx`, uint16), in the order of the image reader that takes
the same `glob` (member names sorted as strings).

The one url is the zip. `params.table` names the CSV member and `params.glob` the images. A row names its image
in the `filename` column; it belongs to the image with the same stem (the file name without folder and
extension), so a table that names the `.tif` originals finds the `.jpg` copies. Three kinds of region are
painted: a `circle` (`cx`, `cy`, `r`) as a disc, a `polygon` (`all_points_x`, `all_points_y`) as the closed
outline of its points, and a `polyline` (the same keys) as `params.polyline` says: the closed outline its points
make with the last joined to the first, alone (`fill`) or together with the disc about its first point through
its second (`fill_with_head_disc`: the first point is the centre of a comet's head, the second is on the head's
rim and the others follow the tail). A pixel is painted when its centre is inside. The id is the region's
1-based number among its image's rows, or the id of its class.

`open_array` reads the zip's directory, the table and the header of the first image; `read` reads the header of
each plane's image, which gives the plane its grid. No pixel is decoded.
"""
import csv
import json
import math
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("filename", "region_shape_attributes", "region_attributes")
OUTLINES = ("polyline", "polygon")
SHAPES = (*OUTLINES, "circle")
ID_MODES = ("instance", "class")
IMAGE_EXTS = (".jpg", ".jpeg", ".png")
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
# the JPEG markers that open a frame header (SOF0..SOF15 without DHT, JPG and DAC), which holds the size
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset({0x01, *range(0xD0, 0xD9)})        # markers without a length: TEM, RST0..7, SOI

POLYLINES = ("fill", "fill_with_head_disc")
# a region's shape: the points of an outline (xs, ys) or None, and a disc (cx, cy, r) or None; a circle is a disc,
# a polygon an outline, a polyline an outline with or without the disc of its head
Shape = tuple[np.ndarray | None, np.ndarray | None, tuple[float, float, float] | None]
Region = tuple[Shape, str | None]       # a shape and its class (ids: class)


def _open_zip(url: str, io: IO) -> ZipFile:
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:      # a server without Range, or a zip that is a deflated member of another
            return ZipFile(io.fetch(url))
    except BadZipFile:
        raise ValueError(f"{url} is not a zip: the url is the zip that holds the images and the table; the CSV "
                         "member goes in params.table and the images' pattern in params.glob") from None


def _stem(name: str) -> str:
    """A file name without its folders and its last extension: 'a/b/CC036_H0_01.tif' -> 'CC036_H0_01'."""
    base = name.replace("\\", "/").rpartition("/")[2].strip()
    head, dot, _ = base.rpartition(".")
    return head if dot and head else base


def _size(buf: bytes, name: str) -> tuple[int, int] | None:
    """(Y, X) from the first bytes of a JPEG or a PNG; None when `buf` ends before the header that holds it."""
    if buf[:8] == PNG:
        if len(buf) < 24:
            return None
        if buf[12:16] != b"IHDR":
            raise ValueError(f"{name}: a PNG whose first chunk is {buf[12:16]!r}, not IHDR")
        size = int.from_bytes(buf[20:24], "big"), int.from_bytes(buf[16:20], "big")
    elif buf[:2] == JPEG:
        i = 2
        while True:
            while i < len(buf) and buf[i] == 0xFF and i + 1 < len(buf) and buf[i + 1] == 0xFF:
                i += 1          # fill bytes before a marker
            if i + 4 > len(buf):
                return None
            marker = buf[i + 1]
            if buf[i] != 0xFF or marker in (0xD9, 0xDA):
                raise ValueError(f"{name}: a JPEG without a frame header before its scan data")
            if marker in BARE:
                i += 2
                continue
            if marker in SOF:
                if i + 9 > len(buf):
                    return None
                size = int.from_bytes(buf[i + 5:i + 7], "big"), int.from_bytes(buf[i + 7:i + 9], "big")
                break
            i += 2 + int.from_bytes(buf[i + 2:i + 4], "big")
    else:
        raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {buf[:8]!r}); the grid of a plane is read "
                         "from its image's header")
    if size[0] <= 0 or size[1] <= 0:
        raise ValueError(f"{name}: its header gives {size[1]}x{size[0]} (width x height), which is not an image size")
    return size


def _image_size(z: ZipFile, member: str, name: str) -> tuple[int, int]:
    """(Y, X) of an image member from its header: the member's start is inflated, not the image decoded."""
    with z.open(member) as f:
        buf = f.read(1 << 16)
        while (size := _size(buf, name)) is None:
            more = f.read(1 << 20)
            if not more:
                raise ValueError(f"{name}: ends before the header that holds its size ({len(buf)} bytes)")
            buf += more
    return size


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _object(text: str, where: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise ValueError(f"{where}: not a JSON object: {text[:120]!r}")
    return value


def _rows(data: bytes, name: str) -> list[tuple[int, str, str, str]]:
    """The rows of a VIA region CSV as (line number, filename, region_shape_attributes, region_attributes)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: not a UTF-8 text file (starts {data[:8]!r})") from None
    reader = csv.reader(StringIO(text, newline=""))
    header: list[str] | None = None
    rows: list[tuple[int, str, str, str]] = []
    col: dict[str, int] = {}
    for row in reader:
        if not any(cell.strip() for cell in row):
            continue
        if header is None:
            header = [h.strip() for h in row]
            header[0] = header[0].lstrip("#").strip()       # VIA 1 wrote the header line as a comment: #filename,...
            col = {c: header.index(c) for c in COLUMNS if header.count(c) == 1}
            continue
        if len(col) < len(COLUMNS):
            example = ", ".join(f"{h!r}: {v[:60]!r}" for h, v in zip(header, row))
            raise ValueError(f"{name}: not a VIA region CSV: its header lacks (or repeats) "
                             f"{[c for c in COLUMNS if c not in col]}; its columns, with the first row's values: "
                             f"{example}")
        if len(row) != len(header):
            raise ValueError(f"{name} line {reader.line_num}: {len(row)} cells under a header of {len(header)}")
        rows.append((reader.line_num, *(row[col[c]] for c in COLUMNS)))
    if header is None or len(col) < len(COLUMNS):
        raise ValueError(f"{name}: not a VIA region CSV: header {header} lacks (or repeats) "
                         f"{[c for c in COLUMNS if c not in col]}")
    return rows


def _geometry(shape: dict, head: bool, where: str) -> Shape:
    """A region's shape in the table's image coordinates. `head`: a polyline gets the disc about its first point
    through its second."""
    if shape.get("name") in OUTLINES:
        xs, ys = shape.get("all_points_x"), shape.get("all_points_y")
        if not (isinstance(xs, list) and isinstance(ys, list) and len(xs) == len(ys) and len(xs) >= 3
                and all(_number(v) for v in xs) and all(_number(v) for v in ys)):
            raise ValueError(f"{where}: a {shape['name']} needs all_points_x and all_points_y, two lists of the "
                             f"same length of at least 3 numbers: {json.dumps(shape)[:160]}")
        disc = None
        if head and shape["name"] == "polyline":
            disc = float(xs[0]), float(ys[0]), math.hypot(xs[1] - xs[0], ys[1] - ys[0])
        return np.asarray(xs, np.float64), np.asarray(ys, np.float64), disc
    cx, cy, r = shape.get("cx"), shape.get("cy"), shape.get("r")
    if not (_number(cx) and _number(cy) and _number(r) and r > 0):
        raise ValueError(f"{where}: a circle needs numbers cx, cy and a positive r: {json.dumps(shape)[:160]}")
    return None, None, (float(cx), float(cy), float(r))


def _extent(g: Shape) -> tuple[float, float, float, float]:
    """x0, x1, y0, y1 of a region as drawn."""
    xs, ys, disc = g
    boxes = []
    if xs is not None and ys is not None:
        boxes.append((float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max())))
    if disc is not None:
        boxes.append((disc[0] - disc[2], disc[0] + disc[2], disc[1] - disc[2], disc[1] + disc[2]))
    return (min(b[0] for b in boxes), max(b[1] for b in boxes), min(b[2] for b in boxes), max(b[3] for b in boxes))


def _mask(g: Shape, grid: tuple[int, int]) -> tuple[int, int, np.ndarray] | None:
    """The pixels of `grid` whose centre (column + 0.5, row + 0.5) is inside the region, as (first row, first
    column, mask of the region's box cut to the grid); None when its box holds no pixel centre of the grid."""
    ny, nx = grid
    xs, ys, disc = g
    x0, x1, y0, y1 = _extent(g)
    r0, r1 = max(math.ceil(y0 - 0.5), 0), min(math.floor(y1 - 0.5) + 1, ny)    # the rows r with y0 <= r + 0.5 <= y1
    c0, c1 = max(math.ceil(x0 - 0.5), 0), min(math.floor(x1 - 0.5) + 1, nx)
    if r1 <= r0 or c1 <= c0:
        return None
    mask = np.zeros((r1 - r0, c1 - c0), bool)
    if disc is not None:        # a disc holds its rim
        dy = np.arange(r0, r1)[:, None] + 0.5 - disc[1]
        dx = np.arange(c0, c1)[None, :] + 0.5 - disc[0]
        mask |= dx * dx + dy * dy <= disc[2] * disc[2]
    if xs is not None and ys is not None:
        # the winding number of the closed outline about each pixel centre: every edge adds +1 (going down) or
        # -1 (going up) to the pixels of the rows it crosses that lie right of the crossing; summed along the row
        turns = np.zeros((r1 - r0, c1 - c0 + 1), np.int32)
        for i in range(len(xs)):
            xa, ya, xb, yb = xs[i], ys[i], xs[(i + 1) % len(xs)], ys[(i + 1) % len(xs)]     # the last joins the first
            if ya == yb:
                continue
            a = max(math.ceil(min(ya, yb) - 0.5), r0)       # the rows whose centre line the edge crosses: an edge
            b = min(math.ceil(max(ya, yb) - 0.5), r1)       # holds its upper end and not its lower one
            if b <= a:
                continue
            rows = np.arange(a, b)
            x = xa + (rows + 0.5 - ya) * ((xb - xa) / (yb - ya))
            cols = np.clip(np.ceil(x - 0.5), c0, c1).astype(np.intp) - c0      # first pixel with its centre at or past
            turns[rows - r0, cols] += 1 if yb > ya else -1
        mask |= np.cumsum(turns[:, :-1], axis=1) != 0
    return r0, c0, mask


def _counts(counter: Counter, limit: int = 12) -> str:
    items = counter.most_common(limit)
    more = f", ... ({len(counter) - limit} more)" if len(counter) > limit else ""
    return ", ".join(f"{k!r} ({n})" for k, n in items) + more


def _attributes(attrs: list[dict]) -> str:
    """What the regions' attributes offer as a class: each key with its values and their region counts."""
    keys: dict[str, Counter] = {}
    for a in attrs:
        for k, v in a.items():
            text = v if isinstance(v, str) else json.dumps(v, sort_keys=True)
            keys.setdefault(k, Counter())[text[:40]] += 1
    return "; ".join(f"{k!r}: {_counts(c, 6)}" for k, c in keys.items()) or "none"


class _Planes:
    axes = "zyx"                # z is there for one image too, as in the image reader this pairs with
    access = "plane"            # a y/x region costs its image's header, in the block the image's reader needs
    voxel_size_nm = None        # a VIA CSV has none
    dtype = np.dtype("uint16")

    def __init__(self, z: ZipFile, url: str, members: list[str], regions: list[list[Region]],
                 ids: str, classes: list[str]):
        self._z, self._url, self._members, self._regions = z, url, members, regions
        self._ids, self._classes = ids, classes
        self._grid = self._size(0)
        self.shape = (len(members), *self._grid)
        self._last: tuple[int, np.ndarray] | None = None        # the last plane painted

    def _name(self, k: int) -> str:
        return f"{self._url}::{self._members[k]}"

    def _size(self, k: int) -> tuple[int, int]:
        return _image_size(self._z, self._members[k], self._name(k))

    @property
    def grid(self) -> tuple[int, int]:
        return self._grid

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._members))[z])[inner]     # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._members))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._grid, self.dtype)[inner].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        """Image k's regions painted (Y, X), on a grid checked against the first image's."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        if k and (size := self._size(k)) != self._grid:
            raise ValueError(f"{self._name(k)}: an image of {size[0]}x{size[1]} (height x width), but the first "
                             f"image {self._name(0)} is {self._grid[0]}x{self._grid[1]}; all planes of one array "
                             "have one grid, so bind the images of each size as their own array, by glob")
        out = np.zeros(self._grid, self.dtype)
        painted = []
        for n, (g, cls) in enumerate(self._regions[k], 1):
            if (m := _mask(g, self._grid)) is not None and (area := int(m[2].sum())):
                painted.append((area, m, n if self._ids == "instance" else self._classes.index(cls) + 1))
        # the larger region first, so that of two that overlap the smaller is on top, and of two of one size the
        # later row (the sort keeps the rows' order)
        for _, (r0, c0, mask), value in sorted(painted, key=lambda p: -p[0]):
            out[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask] = value
        self._last = (k, out)
        return out


def _folders(names: list[str]) -> str:
    folders = Counter(n.rpartition("/")[0] + "/" for n in names if n.lower().endswith(IMAGE_EXTS))
    return _counts(folders, 20) or "none"


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, table, count = p.get("glob"), p.get("table"), p.get("count")
    ids, class_key, classes = p.get("ids", "instance"), p.get("class_key"), p.get("classes")
    polyline, unlisted, overhang = p.get("polyline"), p.get("unlisted"), p.get("overhang", 0)
    if len(src.urls) != 1:
        raise ValueError(f"this snippet takes one url, the zip that holds the images and the table, got "
                         f"{len(src.urls)}")
    url = src.urls[0]
    if ids not in ID_MODES:
        raise ValueError(f"params.ids must be one of {ID_MODES}, got {ids!r}")
    if polyline is not None and polyline not in POLYLINES:
        raise ValueError(f"params.polyline must be one of {POLYLINES}, got {polyline!r}")
    if unlisted not in (None, "background"):
        raise ValueError(f"params.unlisted can only be 'background', got {unlisted!r}")
    if not (isinstance(overhang, int) and not isinstance(overhang, bool) and overhang >= 0):
        raise ValueError(f"params.overhang must be a whole number of pixels >= 0, got {overhang!r}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if ids == "instance" and (class_key is not None or classes is not None):
        raise ValueError("params.class_key and params.classes go with ids: class; with ids: instance every region "
                         "is painted with its number, whatever its class")
    if classes is not None and not (isinstance(classes, list) and classes
                                    and all(isinstance(c, str) and c for c in classes)
                                    and len(set(classes)) == len(classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")

    z = _open_zip(url, io)
    names = [n for n in z.namelist() if not n.endswith("/")]

    # the images: the glob's matches sorted by member name as strings, the order of the image reader
    if not (isinstance(glob, str) and glob):
        raise ValueError(f"params.glob must be the pattern of the image array this label pairs with, e.g. "
                         f"'images/*.jpg', got {glob!r}; the zip's folders of image members, with their file "
                         f"counts: {_folders(names)}")
    members = sorted(n for n in names if fnmatchcase(n, glob))
    if not members:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; the zip's folders of image members, "
                         f"with their file counts: {_folders(names)}")
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count}, but params.glob matches {len(members)} members")
    by_stem: dict[str, int] = {}
    for k, n in enumerate(members):
        other = by_stem.setdefault(_stem(n), k)
        if other != k:
            raise ValueError(f"{members[other]!r} and {n!r} have the same stem {_stem(n)!r}, by which the table "
                             "names an image; choose the images of one folder with params.glob")

    # the table
    tables = [n for n in names if n.lower().endswith(".csv")]
    if not (isinstance(table, str) and table in names):
        raise ValueError(f"params.table must be the member name of the VIA CSV in the zip, got {table!r}; the "
                         f"zip's .csv members: {tables[:20]}")
    where = f"{url}::{table}"
    rows = _rows(z.read(table), where)          # zipfile inflates the member and checks its CRC

    # the regions on the array's images, in table order: plane, geometry, shape name, table line, attributes
    found: list[tuple[int, Shape, str, int, dict]] = []
    listed: set[int] = set()
    left_out: Counter = Counter()
    refused: Counter = Counter()
    for line, filename, shape_text, attr_text in rows:
        k = by_stem.get(_stem(filename))
        if k is None:           # a row of an image that is not among the array's
            left_out[filename] += 1
            continue
        listed.add(k)
        at = f"{where} line {line}"
        shape = _object(shape_text, at)
        if not shape:           # VIA's row for an image without regions
            continue
        if shape.get("name") not in SHAPES:
            refused[str(shape.get("name"))] += 1
            continue
        found.append((k, _geometry(shape, polyline == "fill_with_head_disc", at), shape["name"], line,
                      _object(attr_text, at)))
    if not listed:
        raise ValueError(f"{where}: none of its {len(rows)} rows names an image that params.glob matches. A row "
                         f"belongs to the image with its filename's stem; the table names {sorted(left_out)[:5]}, "
                         f"the glob matches {[n.rpartition('/')[2] for n in members[:5]]}")
    if refused:
        raise ValueError(f"{where}: region shapes this snippet does not paint, with their row counts: "
                         f"{_counts(refused)}; it paints {SHAPES}")
    if not found:
        raise ValueError(f"{where}: the rows of the array's images hold no region")

    # an image that no row names
    unnamed = [members[k] for k in range(len(members)) if k not in listed]
    if unnamed and unlisted != "background":
        raise ValueError(f"{where} names no row for {len(unnamed)} of the {len(members)} images that params.glob "
                         f"matches: {[n.rpartition('/')[2] for n in unnamed[:20]]}"
                         f"{' ...' if len(unnamed) > 20 else ''}. params.unlisted: background makes each a plane "
                         "without a region; an image no row names is not thereby one without objects, so look at "
                         "them first, or choose the images the table names with params.glob")

    # a polyline is an open path in VIA: what it encloses is the binding's statement
    opens = [g for _, g, kind, _, _ in found if kind == "polyline"]
    if opens and polyline is None:
        extent = [max(g[0].max() - g[0].min(), g[1].max() - g[1].min(), 1e-9) for g in opens]
        gaps = sorted(math.hypot(g[0][0] - g[0][-1], g[1][0] - g[1][-1]) / e for g, e in zip(opens, extent))
        steps = sorted(math.hypot(g[0][1] - g[0][0], g[1][1] - g[1][0]) for g in opens)
        raise ValueError(f"{where}: {len(opens)} of the {len(found)} regions on the array's images are polylines, "
                         "which VIA draws as open paths, so params.polyline must say what one encloses. 'fill': "
                         "the closed outline its points make with the last joined to the first, right where the "
                         "annotators traced whole outlines with the polyline tool. 'fill_with_head_disc': that "
                         "outline and the disc about the first point through the second, right where the first "
                         "point marks the centre of an object's head and the second its rim, and the rest its "
                         "tail (the comet assay protocol of Zenodo 6395303). What the paths say: "
                         f"{sum(g == 0 for g in gaps)} end where they start; the gap between the two ends is "
                         f"{gaps[len(gaps) // 2]:.0%} of the path's larger extent at the median and {gaps[-1]:.0%} "
                         f"at most; the first two points are {steps[len(steps) // 2]:.0f} px apart at the median "
                         f"and {steps[-1]:.0f} px at most. Read how the dataset was annotated and lay some "
                         "regions over their images before choosing")

    # the classes
    class_of: list[str | None] = [None] * len(found)
    if ids == "class":
        offer = ("the attributes of the regions on the array's images, with their values and region counts: "
                 + _attributes([f[4] for f in found]))
        if not (isinstance(class_key, str) and class_key):
            raise ValueError(f"ids: class needs params.class_key, the region attribute that holds the class, got "
                             f"{class_key!r}; {offer}")
        values = [f[4].get(class_key) for f in found]
        bad = [i for i, v in enumerate(values) if not (isinstance(v, str) and v.strip())]
        if bad:
            raise ValueError(f"{where} line {found[bad[0]][3]}: region attribute {class_key!r} is missing or not a "
                             f"text value in {len(bad)} of {len(found)} regions; {offer}")
        counts = Counter(v.strip() for v in values)
        if classes is None or set(counts) - set(classes):
            raise ValueError(f"ids: class needs params.classes, every value of {class_key!r} in class id order (id "
                             f"= position, from 1), got {classes!r}; the regions on the array's images have "
                             f"{_counts(counts)}")
        class_of = [v.strip() for v in values]
    regions: list[list[Region]] = [[] for _ in members]
    for (k, g, _, _, _), cls in zip(found, class_of):
        regions[k].append((g, cls))
    most = max(len(rs) for rs in regions)
    if most > 65535:
        raise ValueError(f"{where}: {most} regions on one image exceed uint16 ids")

    array = _Planes(z, url, members, regions, ids, classes or [])

    # every region must lie on the grid: a table drawn on another grid shows as regions beyond the image
    ny, nx = array.grid
    beyond = []
    for k, g, kind, line, _ in found:
        x0, x1, y0, y1 = _extent(g)
        beyond.append((max(-x0, -y0, x1 - nx, y1 - ny), line, k, kind))
    over = [b for b in beyond if b[0] > overhang]
    if over:
        far = max(beyond)
        raise ValueError(f"{where}: {len(over)} of {len(found)} regions ({_counts(Counter(b[3] for b in over))}) "
                         f"reach more than params.overhang = {overhang} px beyond the {nx}x{ny} (width x height) "
                         f"image {members[0]!r}, the furthest by {far[0]:g} px (line {far[1]}, a {far[3]} on "
                         f"{members[far[2]].rpartition('/')[2]!r}). A circle or a head disc at the edge reaches "
                         "beyond it by up to its radius and is cut there; regions far outside are the sign of a "
                         "table drawn on "
                         f"another grid. If these are of the first kind, set params.overhang to {math.ceil(far[0])}")
    return array
