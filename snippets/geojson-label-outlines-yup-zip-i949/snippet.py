"""A label only: the outlines of GeoJSON files whose features are told apart by `properties.label` and whose y
axis points up, one file per z plane, filled as instance ids on the pixel grid the file's own `bbox` states.

Each sample of the dataset is a folder with its channel images and one `annotation.json` (some start with a UTF-8
byte order mark): a FeatureCollection with `bbox: [0, 0, width - 1, height - 1]`, the frame of the images, and one
feature per object, `properties.label` saying what it outlines ('nuclei', 'cyto'). The outlines of the two kinds
overlap, so an array holds the features of one label, `params.label`. A feature is a `Polygon`, or a `LineString`:
an outline drawn by hand and left open, which is closed here from its last point to its first.

The annotation tool's y axis points up from the image's lower edge: the pixel in row r and column c of the image
lies at x = c, y = height - r. The urls are the files, usually one member glob of a zip; `params.key` reads each
file's plane from its name, as the reader of the images reads theirs, so that both order their planes alike.
`open_array` reads the zip's directory and the first file (for its bbox); `read` fetches the files of the planes
it is asked for and fills the features that reach into the region. See README.md."""
import json
import re
from collections import Counter

import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

GLOB_CHARS = "*?["
SHOWN = 8                       # names or keys quoted in an error
BATCH = 1 << 22                 # pixels (summed bounding boxes) of the features filled in one numpy pass
HELD = 8                        # planes whose parsed outlines are kept between reads
FILLED = ("Polygon", "MultiPolygon", "LineString")


def _split(url: str) -> tuple[str, str | None]:
    """(container url, zip member or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    """What a key is searched in and what an error calls a file: a zip member's name, folders included (every
    file here is called annotation.json), or a plain file's whole url."""
    return _split(url)[1] or url


def _natural(key: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key: runs of digits compare as numbers (2 before 10), ties by the text itself."""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"(\d+)", key) if p], key


def _some(items: list) -> str:
    """The first SHOWN of a list, quoted, for an error."""
    return ", ".join(map(repr, items[:SHOWN])) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _sidecar(name: str) -> bool:
    """A macOS AppleDouble file (`__MACOSX/.../._annotation.json`): named like the file it describes, no JSON."""
    return name.startswith("__MACOSX/") or name.rsplit("/", 1)[-1].startswith("._")


def _named(urls: list[str]) -> str:
    """How the chosen files are named, for an error: their names with each run of digits written N, with how
    many files have that form and one of them."""
    forms: dict[str, list[str]] = {}
    for u in urls:
        forms.setdefault(re.sub(r"\d+", "N", _name(u)), []).append(_name(u))
    shown = [f"{form!r} ({len(v)} files, e.g. {min(v, key=_natural)!r})"
             for form, v in sorted(forms.items(), key=lambda kv: -len(kv[1]))]
    return "; ".join(shown[:SHOWN]) + (f"; and {len(shown) - SHOWN} more forms" if len(shown) > SHOWN else "")


def _expand(urls: object, io: IO, param: str) -> list[str]:
    """The files the urls stand for (`io.expand`), once each, without the macOS sidecars a glob also matches."""
    if not (isinstance(urls, (list, tuple)) and urls and all(isinstance(u, str) and u for u in urls)):
        raise ValueError(f"{param} must be a list of urls (<zip url>::<member or glob>, or plain file urls), got "
                         f"{urls!r}")
    out: dict[str, None] = {}
    for url in urls:
        member = _split(url)[1]
        glob = member is not None and any(ch in member for ch in GLOB_CHARS)
        kept = [u for u in io.expand(url) if not (glob and _sidecar(_name(u)))]
        if not kept:
            raise ValueError(f"{param}: {url} matches only macOS sidecar files (__MACOSX/, ._name), which hold no "
                             "annotation; write the glob with the folders of the files, e.g. "
                             "<zip>::<top folder>/<set>/*/annotation.json")
        out.update(dict.fromkeys(kept))
    return list(out)


def _expression(params: dict, param: str, urls: list[str], example: str) -> re.Pattern:
    """The regular expression of that param, compiled and checked: it has a group named z."""
    value = params.get(param)
    how = ("a regular expression (Python re) searched in each file's name (a zip member's name with its folders), "
           f"with the group (?P<z>...) around the part that names the plane, e.g. {example}")
    offer = f"The {len(urls)} files of the urls are named (digits written N): {_named(urls)}"
    if value is None:
        raise ValueError(f"params.{param} is not set. It is {how}. {offer}")
    if not (isinstance(value, str) and value):
        raise ValueError(f"params.{param} must be {how}; got {value!r}. {offer}")
    try:
        expression = re.compile(value)
    except re.error as e:
        raise ValueError(f"params.{param} {value!r} is not a regular expression: {e}. It is {how}") from None
    if "z" not in expression.groupindex:
        raise ValueError(f"params.{param} {value!r} has no group named z. It is {how}. {offer}")
    return expression


def _planes(urls: list[str], key: re.Pattern, param: str, one_file: bool) -> dict[str, str]:
    """{plane key: a file of that plane}, as `key` reads the files' names. A file without a key raises, and so do
    two files of one plane where a plane is one file (the annotation files; a raw plane has a file per channel)."""
    planes: dict[str, str] = {}
    for url in urls:
        m = key.search(_name(url))
        z = m.group("z") if m else None
        if not z:
            raise ValueError(f"params.{param} {key.pattern!r} reads no plane key from {_name(url)!r}, which the urls "
                             "name. Narrow the urls' glob to the files of this array, or widen the expression. The "
                             f"{len(urls)} files of the urls are named (digits written N): {_named(urls)}")
        other = planes.setdefault(z, url)
        if other != url and one_file:
            raise ValueError(f"params.{param} {key.pattern!r} reads the plane {z!r} from both {_name(other)!r} and "
                             f"{_name(url)!r}; a plane is one annotation file. Narrow the urls' glob to one set of "
                             "samples, or write an expression that tells the two apart")
    return planes


def _span(key: int | slice, n: int) -> tuple[int, int, int | np.ndarray]:
    """What `key` asks of an axis of length n: (lo, hi, index into [lo, hi)); an int index drops the axis."""
    if isinstance(key, slice):
        idx = np.arange(n)[key]
        if idx.size == 0:
            return 0, 0, idx
        lo = int(idx.min())
        return lo, int(idx.max()) + 1, idx - lo
    k = range(n)[key]           # IndexError when out of range, like numpy
    return k, k + 1, 0


def _ramp(first: np.ndarray, count: np.ndarray) -> np.ndarray:
    """first[0], first[0]+1, ... (count[0] values), first[1], ... : every run of integers, concatenated."""
    total = int(count.sum())
    return np.repeat(first - (np.cumsum(count) - count), count) + np.arange(total, dtype=np.int64)


def _document(io: IO, url: str) -> tuple[list, tuple[int, int]]:
    """The features of one annotation file and the image frame (height, width) its bbox states."""
    name = _name(url)
    text = io.fetch(url).read_bytes().decode("utf-8-sig")       # 60 of the dataset's 205 files start with a BOM
    if not text.strip():
        raise ValueError(f"{name} is empty: it states no objects, which is not the statement that its image holds "
                         "none. Leave the file and its image out of the binding")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"{name}: not valid JSON at character {e.pos}: {e.msg}") from None
    if not (isinstance(doc, dict) and doc.get("type") == "FeatureCollection" and isinstance(doc.get("features"), list)):
        kind = doc.get("type") if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{name}: a JSON {kind!r}, not a GeoJSON FeatureCollection with a list of features")
    box = doc.get("bbox")
    if not (isinstance(box, list) and len(box) == 4
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v == int(v) for v in box)
            and box[0] == 0 and box[1] == 0 and box[2] >= 0 and box[3] >= 0):
        raise ValueError(f"{name}: its bbox is {box!r}, not [0, 0, width - 1, height - 1]. This snippet takes the "
                         "pixel grid and the origin of the y axis, which points up, from that statement of the "
                         "image's frame; a GeoJSON file without it is another reader's")
    return doc["features"], (int(box[3]) + 1, int(box[2]) + 1)


def _label(feature: object, where: str) -> str | None:
    """What a feature outlines: properties.label; None for a feature without one."""
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise ValueError(f"{where} is not a GeoJSON Feature")
    label = (feature.get("properties") or {}).get("label")
    if label is not None and not isinstance(label, str):
        raise ValueError(f"{where}: properties.label is {label!r}, not a name")
    return label


def _offers(seen: Counter) -> str:
    """The labels of a file with their feature counts: what `label` and `other_labels` choose from."""
    return ", ".join(f"{k!r} ({v})" for k, v in sorted(seen.items(), key=lambda kv: str(kv[0]))) or "no features"


def _area(xy: np.ndarray) -> float:
    """The area a closed ring encloses (shoelace), in pixels."""
    x, y = xy[:, 0], xy[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _rings(geometry: object, where: str) -> tuple[list[np.ndarray], float]:
    """Every ring of a feature as an (n, 2) array of x, y in the file's coordinates, and the area the feature
    covers. A Polygon's first ring less its other rings (its holes); a MultiPolygon is its polygons; a LineString
    is one ring, closed from its last point to its first."""
    kind = geometry.get("type") if isinstance(geometry, dict) else None
    if kind not in FILLED:
        what = "no geometry" if geometry is None else f"a {kind!r} geometry, which outlines nothing"
        raise ValueError(f"{where} has {what}; this snippet fills {', '.join(FILLED)} and passes over no feature "
                         "of the label it is asked for")
    coordinates = geometry.get("coordinates")
    polygons = {"Polygon": [coordinates], "LineString": [[coordinates]]}.get(kind, coordinates)
    rings, area = [], 0.0
    for polygon in polygons if isinstance(polygons, list) else []:
        for hole, ring in enumerate(polygon if isinstance(polygon, list) else []):
            try:
                xy = np.asarray(ring, dtype=np.float64)
            except (TypeError, ValueError):
                xy = np.zeros((0, 0))
            if xy.ndim != 2 or xy.shape[1] < 2 or not len(xy) or not np.isfinite(xy[:, :2]).all():
                raise ValueError(f"{where}: its {kind} has an outline that is not a list of finite [x, y] positions")
            rings.append(xy[:, :2])
            area += -_area(xy) if hole else _area(xy)
    if not rings:
        raise ValueError(f"{where} is a {kind} without positions: it states an object and no outline")
    return rings, area


class _Plane:
    """The kept features of one file, in the order they are painted: the id each paints, its bounding box, its
    edges, all in the file's own coordinates (x to the right, y up), as the file writes them."""

    def __init__(self, values: list[int], starts: list[int], boxes: list[tuple], edges: list[np.ndarray]):
        self.values = np.array(values, dtype=np.int64)
        self.starts = np.array(starts, dtype=np.int64)                          # one more entry than features
        self.boxes = np.array(boxes, dtype=np.float64).reshape(-1, 4)           # y min, y max, x min, x max
        self.edges = np.concatenate(edges) if edges else np.zeros((0, 4))       # xa, ya, xb, yb; none horizontal


class _Outlines:
    """zyx uint32. A pixel holds the 1-based position in its plane's file of the feature of params.label whose
    outline encloses the pixel, 0 where there is none. Where outlines overlap, the feature of the smaller area is
    kept (it is painted after the larger, so an object lying in another stays; of two equal ones the later in the
    file)."""

    def __init__(self, io: IO, urls: list[str], yx: tuple[int, int], label: str | None, others: list):
        self._io, self._urls, self._yx, self._label, self._others = io, urls, yx, label, others
        self._planes: dict[int, _Plane] = {}        # the last HELD planes read
        self.axes = "zyx"
        self.shape = (len(urls), *yx)
        self.dtype = np.dtype("uint32")
        self.voxel_size_nm = None       # the files state pixels, and the frame in pixels; no physical size
        self.access = "plane"           # one file per plane, fetched whole for any region of it

    def _load(self, k: int) -> _Plane:
        """Plane k's file as the edges of its kept features; every refusal names the file and what it holds."""
        url = self._urls[k]
        name = _name(url)
        features, frame = _document(self._io, url)
        if frame != self._yx:
            raise ValueError(f"{name}: its bbox states an image of {frame[0]} x {frame[1]} pixels (height x width), "
                             f"but the array's planes are {self._yx[0]} x {self._yx[1]}, the frame of its first "
                             f"file {_name(self._urls[0])}; an array has one shape. Narrow the urls to the samples "
                             "of one image size")
        labels = [_label(feature, f"{name}: feature {number}") for number, feature in enumerate(features, 1)]
        seen = Counter(labels)
        unlisted = sorted({v for v in seen if v != self._label and v not in self._others}, key=str)
        if unlisted:
            raise ValueError(
                f"{name}: its features are labelled {_offers(seen)} (properties.label); {unlisted} are neither "
                f"params.label {self._label!r} nor in params.other_labels {self._others}. An array holds the "
                "features of one label, so name that one as params.label and every other one the files hold (null "
                "for features without a label) in params.other_labels: a label spelt another way is then not read "
                "as a plane without objects")
        kept = []
        for number, (feature, label) in enumerate(zip(features, labels), 1):
            if label == self._label:
                rings, area = _rings(feature.get("geometry"), f"{name}: feature {number} ({label!r})")
                kept.append((-area, number, rings))
        values, starts, boxes, edges, total = [], [0], [], [], 0
        for _, number, rings in sorted(kept, key=lambda f: f[:2]):             # the larger first, then file order
            a = np.concatenate(rings)
            b = np.concatenate([np.roll(r, -1, axis=0) for r in rings])        # every outline closed onto itself
            slanted = a[:, 1] != b[:, 1]                                       # a horizontal edge crosses no row
            values.append(number)
            boxes.append((a[:, 1].min(), a[:, 1].max(), a[:, 0].min(), a[:, 0].max()))
            edges.append(np.concatenate([a[slanted], b[slanted]], axis=1))
            total += int(slanted.sum())
            starts.append(total)
        return _Plane(values, starts, boxes, edges)

    def _plane(self, k: int) -> _Plane:
        if k not in self._planes:
            plane = self._load(k)
            while len(self._planes) >= HELD:
                del self._planes[next(iter(self._planes))]      # the one read longest ago
            self._planes[k] = plane
        return self._planes[k]

    @staticmethod
    def _fill(out: np.ndarray, plane: _Plane, feats: np.ndarray, top: int, x0: int) -> None:
        """Fill the features `feats` (ascending: in painting order) of `plane` into `out`, whose first row lies
        at y = top in the file's coordinates, each further row 1 lower, and whose first column is x0. The pixel
        of row r and column c of the image is the point x = c, y = height - r, and it is inside an outline when
        a ray from it towards larger x crosses the outline's edges an odd number of times."""
        (ny, nx), count = out.shape, plane.starts[feats + 1] - plane.starts[feats]
        owner = np.repeat(np.arange(len(feats)), count)
        xa, ya, xb, yb = plane.edges[_ramp(plane.starts[feats], count)].T
        # an edge crosses the rows whose y lies in (min y, max y]: each vertex counts once
        first = np.maximum(np.floor(np.minimum(ya, yb)).astype(np.int64) + 1, top - ny + 1)
        rows = np.maximum(np.minimum(np.floor(np.maximum(ya, yb)).astype(np.int64), top) + 1 - first, 0)
        edge, y = np.repeat(np.arange(len(first)), rows), _ramp(first, rows)
        cross = xa[edge] + (y - ya[edge]) * (xb[edge] - xa[edge]) / (yb[edge] - ya[edge])
        # the first column at or right of the crossing, kept within the region
        col = np.clip(np.ceil(cross), x0, x0 + nx).astype(np.int64)
        owner = owner[edge]
        order = np.lexsort((col, y, owner))
        a, b = order[0::2], order[1::2]             # per feature and row, crossings pair up into inside spans
        if len(order) % 2 or (y[a] != y[b]).any() or (owner[a] != owner[b]).any():
            raise ValueError("an outline has an odd number of row crossings")      # closed rings never do
        length = col[b] - col[a]
        a, length = a[length > 0], length[length > 0]
        pixels = _ramp((top - y[a]) * nx + col[a] - x0, length)
        # spans are in painting order and a repeated index keeps its last value: the later painted wins an overlap
        out.reshape(-1)[pixels] = np.repeat(plane.values[feats][owner[a]], length)

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the features whose boxes reach into them are filled."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        plane = self._plane(k)
        if len(plane.values):
            top, low = self._yx[0] - y0, self._yx[0] - y1 + 1       # the y of the region's first and last row
            ymin, ymax, xmin, xmax = plane.boxes.T
            feats = np.flatnonzero((ymax >= low) & (ymin < top) & (xmax >= x0) & (xmin < x1))
            area = ((np.minimum(ymax[feats], top) - np.maximum(ymin[feats], low) + 1)
                    * (np.minimum(xmax[feats], x1) - np.maximum(xmin[feats], x0) + 1))
            cuts = np.flatnonzero(np.diff(np.cumsum(area) // BATCH)) + 1
            for batch in np.split(feats, cuts):
                if len(batch):
                    self._fill(out, plane, batch, top, x0)
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, yi = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, xi = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._urls)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._draw(range(n)[z], y0, y1, x0, x1)[yi][..., xi])   # IndexError like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[yi][..., xi] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[yi][..., xi]              # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    label, others = params.get("label"), params.get("other_labels")
    if others is None:
        others = []
    if not (isinstance(others, list) and all(v is None or isinstance(v, str) for v in others)
            and len(set(others)) == len(others)):
        raise ValueError("params.other_labels must be a list of distinct label names (properties.label; null for "
                         f"features without one), got {others!r}")
    urls = _expand(list(src.urls), io, "the binding's urls")
    key = _expression(params, "key", urls, r"(?P<z>\d+)/annotation\.json$")
    planes = _planes(urls, key, "key", True)
    order = sorted(planes, key=_natural)

    pair_urls = params.get("pair_urls")
    if pair_urls is None and params.get("pair_key") is not None:
        raise ValueError("params.pair_key reads the plane keys of the files of params.pair_urls, which is not set")
    if pair_urls is not None:
        # the plane keys of the image array this label is bound to, read from its file names as its reader does
        theirs = _expand(pair_urls, io, "params.pair_urls")
        pair_key = _expression(params, "pair_key", theirs, r"(?P<z>\d+)/channel(?P<c>\d)\.tif$")
        other = sorted(_planes(theirs, pair_key, "pair_key", False), key=_natural)
        if order != other:
            here = [k for k in order if k not in set(other)]
            there = [k for k in other if k not in set(order)]
            raise ValueError(f"the {len(order)} plane keys of the annotation files and the {len(other)} of "
                             f"params.pair_urls do not pair plane for plane: {len(here)} only here ({_some(here)}), "
                             f"{len(there)} only there ({_some(there)}). A key is the text the z group matches, so "
                             "'07' and '7' differ; narrow both arrays' urls to the samples that have images and an "
                             "annotation file")

    files = [planes[z] for z in order]
    features, frame = _document(io, files[0])          # the first file's bbox is the grid; later files are checked
    if not (isinstance(label, str) and label) or label in others:
        seen = Counter(_label(f, f"{_name(files[0])}: feature {n}") for n, f in enumerate(features, 1))
        why = ("is not set" if label is None else f"is {label!r}, which params.other_labels names too" if label in others
               else f"must be one label name, got {label!r}")
        raise ValueError(f"params.label {why}. It is the value of properties.label of the features this array "
                         "holds; the features of the files' other labels overlap them and make another array "
                         f"(list them in params.other_labels). The first file, {_name(files[0])}, has features "
                         f"labelled {_offers(seen)}")
    return _Outlines(io, files, frame, label, others)
