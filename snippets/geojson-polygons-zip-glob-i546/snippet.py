"""A label only: the polygons of GeoJSON files (QuPath exports), one file per z plane, filled on the pixel grid
of the images they were drawn on, as instance ids or, given `classes`, as semantic ids.

The urls are the GeoJSON files, usually one member glob of a zip (`<zip>::<glob>`). `params.pair_urls` holds
the urls of the image array the label pairs with, which may lie in another zip: the planes follow those images,
each image `<stem>.<ext>` taking the GeoJSON `<stem><params.suffix>.geojson`, and the first image, a TIFF, gives
the grid from its first page's header. `params.shape` gives the grid instead of a TIFF.

Coordinates are pixels of the image, x to the right and y down, an integer coordinate being a pixel corner. A
pixel belongs to a feature when its centre lies inside the feature's Polygon or MultiPolygon (even-odd rule
over all its rings, so holes are holes). `open_array` reads the listings and at most one TIFF header; `read`
fetches the GeoJSON files of the planes it is asked for and fills the features that reach into the region.
See README.md."""
import json
from collections import Counter

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

JSON_ENDINGS = (".geojson", ".json")
BATCH = 1 << 22                 # pixels (summed bounding boxes) of the features filled in one numpy pass
OUTSIDE = 1.0                   # pixels a polygon may reach beyond the grid before the pairing is refused
HELD = 8                        # planes whose parsed polygons are kept between reads
MAX_CLASSES = 255               # uint8 semantic ids


def _name(url: str) -> str:
    """The file name a url ends in: of the member after `::`, else of the path; no folders, no query."""
    tail = url.rsplit("::", 1)[1] if "::" in url else url.split("?", 1)[0].split("#", 1)[0]
    return tail.rstrip("/").rsplit("/", 1)[-1]


def _stem(name: str, endings: tuple[str, ...] = ()) -> str:
    """`name` without one of `endings` (any case), else without its last extension."""
    for ending in endings:
        if name.lower().endswith(ending) and len(name) > len(ending):
            return name[:-len(ending)]
    return name.rpartition(".")[0] or name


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


def _features(doc: object, name: str) -> list:
    """The features of a decoded GeoJSON document: a FeatureCollection's, a bare list, or a lone Feature."""
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict) and isinstance(doc.get("features"), list):
        return doc["features"]
    if isinstance(doc, dict) and doc.get("type") == "Feature":
        return [doc]
    kind = doc.get("type") if isinstance(doc, dict) else type(doc).__name__
    raise ValueError(f"{name}: a GeoJSON {kind!r}, not a FeatureCollection, a list of features or a Feature")


def _class(feature: dict, where: str) -> str | None:
    """A feature's QuPath classification name: properties.classification.name (a bare string in old exports);
    None for a feature without one."""
    cls = (feature.get("properties") or {}).get("classification")
    cls = cls.get("name") if isinstance(cls, dict) else cls
    if cls is not None and not isinstance(cls, str):
        raise ValueError(f"{where}: properties.classification is {cls!r}, not a name")
    return cls


def _area(xy: np.ndarray) -> float:
    """The area a ring encloses (shoelace), in pixels."""
    x, y = xy[:, 0], xy[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _rings(geometry: object, where: str) -> tuple[list[np.ndarray], float]:
    """Every ring of a Polygon or MultiPolygon as an (n, 2) array of x, y, and the area the geometry covers: of
    each polygon its first ring's, less its other rings' (its holes)."""
    kind = geometry.get("type") if isinstance(geometry, dict) else None
    if kind == "Polygon":
        polygons = [geometry.get("coordinates")]
    elif kind == "MultiPolygon":
        polygons = geometry.get("coordinates")
    else:
        what = "no geometry" if geometry is None else f"a {kind!r} geometry, which encloses no pixels"
        raise ValueError(f"{where} has {what}; only Polygon and MultiPolygon are filled, and no feature is "
                         "passed over (name the classes to leave out in params.drop_classes)")
    rings, area = [], 0.0
    for polygon in polygons or []:
        for hole, ring in enumerate(polygon or []):
            try:
                xy = np.asarray(ring, dtype=np.float64)
            except (TypeError, ValueError):
                xy = np.zeros((0, 0))
            if xy.ndim != 2 or xy.shape[1] < 2 or len(xy) < 3 or not np.isfinite(xy[:, :2]).all():
                raise ValueError(f"{where} has a ring that is not 3 or more finite [x, y] positions")
            rings.append(xy[:, :2])
            area += -_area(xy) if hole else _area(xy)
    if not rings:
        raise ValueError(f"{where} is a {kind} without a ring: it states an object and no outline")
    return rings, area


def _offers(seen: Counter) -> str:
    """The classification names of a file with their feature counts: what `classes` can choose from."""
    return ", ".join(f"{k!r} ({v})" for k, v in sorted(seen.items(), key=lambda kv: str(kv[0]))) or "no features"


class _Plane:
    """The kept features of one file, in the order they are painted: the value each paints, its bounding box,
    its edges."""

    def __init__(self, values: list[int], starts: list[int], boxes: list[tuple], edges: list[np.ndarray]):
        self.values = np.array(values, dtype=np.int64)
        self.starts = np.array(starts, dtype=np.int64)                          # one more entry than features
        self.boxes = np.array(boxes, dtype=np.float64).reshape(-1, 4)           # y min, y max, x min, x max
        self.edges = np.concatenate(edges) if edges else np.zeros((0, 4))       # xa, ya, xb, yb; none horizontal


class _Polygons:
    """zyx (yx for one file). Instance form: a pixel holds the 1-based position in its plane's file of the
    feature that encloses the pixel's centre. Semantic form: the 1-based position of that feature's class in
    params.classes. Where features overlap, the one of the smaller area is kept (it is painted after the larger,
    so an object lying in another stays; of two equal ones the later in the file); 0 where there is none."""

    def __init__(self, io: IO, urls: list[str], yx: tuple[int, int], voxel_size_nm: dict[str, float] | None,
                 classes: list | None, drop: list):
        self._io, self._urls, self._yx, self._classes, self._drop = io, urls, yx, classes, drop
        self._planes: dict[int, _Plane] = {}        # the last HELD planes read
        self.axes = ("z" if len(urls) > 1 else "") + "yx"
        self.shape = ((len(urls),) if len(urls) > 1 else ()) + yx
        self.dtype = np.dtype("uint32" if classes is None else "uint8")
        self.voxel_size_nm = voxel_size_nm
        self.access = "plane"           # one GeoJSON file per plane, fetched whole for any region of it

    def _load(self, k: int) -> _Plane:
        """Plane k's file as the edges of its kept features; every refusal names the file and what it holds."""
        url = self._urls[k]
        name = _name(url)
        text = self._io.fetch(url).read_bytes().decode("utf-8-sig")
        if not text.strip():
            raise ValueError(f"{url} is empty: it states no objects, which is not the statement that its image "
                             "holds none. Leave the file and its image out of the binding")
        try:
            features = _features(json.loads(text), name)
        except json.JSONDecodeError as e:
            raise ValueError(f"{url}: not valid JSON at character {e.pos}: {e.msg}") from None
        names = []
        for number, feature in enumerate(features, 1):
            if not isinstance(feature, dict) or feature.get("type") != "Feature":
                raise ValueError(f"{name}: feature {number} is not a GeoJSON Feature")
            names.append(_class(feature, f"{name}: feature {number}"))
        seen = Counter(names)
        if self._classes is not None:
            unlisted = sorted({c for c in seen if c not in self._classes and c not in self._drop}, key=str)
            if unlisted:
                raise ValueError(
                    f"{name}: its features are classified {_offers(seen)}; {unlisted} are neither in "
                    f"params.classes {self._classes} nor in params.drop_classes {self._drop}. A semantic id is the "
                    "position of a feature's class in params.classes, so list every class of every file (null for "
                    "features without one), or name in drop_classes the ones to leave out")
        kept = []
        for number, (feature, cls) in enumerate(zip(features, names), 1):
            if cls not in self._drop:
                rings, area = _rings(feature.get("geometry"), f"{name}: feature {number} ({cls!r})")
                kept.append((-area, number, cls, rings))
        values, starts, boxes, edges, total = [], [0], [], [], 0
        for _, number, cls, rings in sorted(kept, key=lambda f: f[:2]):        # the larger first, then file order
            a = np.concatenate(rings)
            b = np.concatenate([np.roll(r, -1, axis=0) for r in rings])        # every ring closed onto itself
            slanted = a[:, 1] != b[:, 1]                                       # a horizontal edge crosses no row
            values.append(number if self._classes is None else self._classes.index(cls) + 1)
            boxes.append((a[:, 1].min(), a[:, 1].max(), a[:, 0].min(), a[:, 0].max()))
            edges.append(np.concatenate([a[slanted], b[slanted]], axis=1))
            total += int(slanted.sum())
            starts.append(total)
        plane = _Plane(values, starts, boxes, edges)
        if len(values):
            lo, hi, (ny, nx) = plane.boxes.min(axis=0), plane.boxes.max(axis=0), self._yx
            if lo[0] < -OUTSIDE or lo[2] < -OUTSIDE or hi[1] > ny + OUTSIDE or hi[3] > nx + OUTSIDE:
                raise ValueError(f"{name}: the polygons span x {lo[2]:g}..{hi[3]:g}, y {lo[0]:g}..{hi[1]:g}, "
                                 f"outside the {nx} x {ny} pixels (x, y) of the grid: not that image's pixel frame "
                                 "(a wrong pairing or params.shape, or coordinates of a larger slide)")
        return plane

    def _plane(self, k: int) -> _Plane:
        if k not in self._planes:
            plane = self._load(k)
            while len(self._planes) >= HELD:
                del self._planes[next(iter(self._planes))]      # the one read longest ago
            self._planes[k] = plane
        return self._planes[k]

    @staticmethod
    def _fill(out: np.ndarray, plane: _Plane, feats: np.ndarray, y0: int, x0: int) -> None:
        """Fill the features `feats` (ascending: in painting order) of `plane` into `out`, whose corner is image
        pixel (y0, x0)."""
        (ny, nx), count = out.shape, plane.starts[feats + 1] - plane.starts[feats]
        owner = np.repeat(np.arange(len(feats)), count)
        xa, ya, xb, yb = plane.edges[_ramp(plane.starts[feats], count)].T
        # an edge crosses the rows whose centre r + 0.5 lies in [min y, max y): each vertex counts once
        first = np.maximum(np.ceil(np.minimum(ya, yb) - 0.5).astype(np.int64), y0)
        rows = np.maximum(np.minimum(np.ceil(np.maximum(ya, yb) - 0.5).astype(np.int64), y0 + ny) - first, 0)
        edge, row = np.repeat(np.arange(len(first)), rows), _ramp(first, rows)
        cross = xa[edge] + (row + 0.5 - ya[edge]) * (xb[edge] - xa[edge]) / (yb[edge] - ya[edge])
        # the first column whose centre is at or right of the crossing, kept within the region
        col = np.clip(np.ceil(cross - 0.5), x0, x0 + nx).astype(np.int64)
        owner = owner[edge]
        order = np.lexsort((col, row, owner))
        a, b = order[0::2], order[1::2]             # per feature and row, crossings pair up into inside spans
        if len(order) % 2 or (row[a] != row[b]).any() or (owner[a] != owner[b]).any():
            raise ValueError("a polygon has an odd number of row crossings")       # closed rings never do
        length = col[b] - col[a]
        a, length = a[length > 0], length[length > 0]
        pixels = _ramp((row[a] - y0) * nx + col[a] - x0, length)
        # spans are in painting order and a repeated index keeps its last value: the later painted wins an overlap
        out.reshape(-1)[pixels] = np.repeat(plane.values[feats][owner[a]], length)

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the features whose boxes reach into them are filled."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        plane = self._plane(k)
        if len(plane.values):
            ymin, ymax, xmin, xmax = plane.boxes.T
            feats = np.flatnonzero((ymax > y0) & (ymin < y1) & (xmax > x0) & (xmin < x1))
            area = ((np.minimum(ymax[feats], y1) - np.maximum(ymin[feats], y0) + 1)
                    * (np.minimum(xmax[feats], x1) - np.maximum(xmin[feats], x0) + 1))
            cuts = np.flatnonzero(np.diff(np.cumsum(area) // BATCH)) + 1
            for batch in np.split(feats, cuts):
                if len(batch):
                    self._fill(out, plane, batch, y0, x0)
        return out

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, yi = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, xi = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._urls)
        if "z" not in self.axes:
            return np.array(self._draw(0, y0, y1, x0, x1)[yi][..., xi])
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._draw(range(n)[z], y0, y1, x0, x1)[yi][..., xi])   # IndexError like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[yi][..., xi] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[yi][..., xi]              # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)


def _tiff_grid(io: IO, url: str) -> tuple[tuple[int, int], dict[str, float] | None]:
    """(y, x) of the TIFF's first page from its header, and the pixel size where its resolution tags state one
    in a physical unit (ResolutionUnit inch or centimetre); no pixel is read."""
    try:
        fh = io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        fh = open(io.fetch(url), "rb")
    with fh:
        head = fh.read(4)
        if head not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
            raise ValueError(f"{url} is not a TIFF (it starts {head!r}), so this snippet takes no grid from it; "
                             "give the images' size as params.shape: [y, x]")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page, size = tif.pages[0], {}
            tags = page.tags
            # nm per unit: 2 = inch, 3 = centimetre; a file without the tag, or with 1 (no unit), states no size
            unit = {2: 25.4e6, 3: 1e7}.get(int(tags["ResolutionUnit"].value)) if "ResolutionUnit" in tags else None
            for axis, tag in (("y", "YResolution"), ("x", "XResolution")):
                num, den = tags[tag].value if tag in tags else (0, 0)
                if unit and num and den:
                    size[axis] = unit * den / num
            return (int(page.imagelength), int(page.imagewidth)), (size if len(size) == 2 else None)


def _names(params: dict, key: str) -> list | None:
    value = params.get(key)
    if value is None:
        return None
    if not (isinstance(value, list) and value and all(v is None or isinstance(v, str) for v in value)
            and len(set(value)) == len(value)):
        raise ValueError(f"params.{key} must be a list of distinct classification names "
                         f"(properties.classification.name; null for features without one), got {value!r}")
    return value


def _expand(urls: list | tuple, io: IO, what: str) -> list[str]:
    out = [u for url in urls for u in io.expand(url)]
    if not out or len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) must name at least one file, each once")
    return out


def _paired(jsons: list[str], images: list[str], suffix: str) -> list[str]:
    """The GeoJSON of each image, in the images' order: `<image stem><suffix>` is the GeoJSON's stem."""
    by_stem: dict[str, str] = {}
    for url in jsons:
        stem = _stem(_name(url), JSON_ENDINGS)
        if stem in by_stem:
            raise ValueError(f"{by_stem[stem]} and {url} have one stem, {stem!r}: an image cannot choose between "
                             "them; narrow the urls")
        by_stem[stem] = url
    stems = [_stem(_name(url)) for url in images]
    twice = [s for s, c in Counter(stems).items() if c > 1]
    if twice:
        raise ValueError(f"params.pair_urls names {len(twice)} image stems more than once, e.g. {twice[:3]}")
    wanted = {s + suffix for s in stems}
    orphans = [s for s in stems if s + suffix not in by_stem]
    extra = sorted(set(by_stem) - wanted)
    if orphans or extra:
        fits = sorted({stem[len(s):] for s in stems for stem in by_stem if stem.startswith(s)}, key=len)
        missing = ([f"{len(orphans)} of the {len(stems)} images of params.pair_urls have no GeoJSON "
                    f"'<image stem>{suffix}.geojson' (e.g. {orphans[:3]})"] if orphans else [])
        if extra:
            missing.append(f"{len(extra)} of the {len(by_stem)} GeoJSON files have no image (e.g. {extra[:3]})")
        raise ValueError(
            f"with params.suffix {suffix!r}, {' and '.join(missing)}. Image stems look like {stems[:2]}, GeoJSON "
            f"stems like {sorted(by_stem)[:2]}; what GeoJSON stems add to an image stem they start with: "
            f"{fits[:8] or 'nothing fits'}. Set params.suffix to it, and narrow the urls or pair_urls to the "
            "files that have a partner: a missing file is not read as an image without objects")
    return [by_stem[s + suffix] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    classes, drop = _names(params, "classes"), _names(params, "drop_classes") or []
    if classes is not None and len(classes) > MAX_CLASSES:
        raise ValueError(f"params.classes has {len(classes)} names; the uint8 ids hold {MAX_CLASSES}")
    both = [c for c in classes or [] if c in drop]
    if both:
        raise ValueError(f"{both} are in params.classes and in params.drop_classes; a class is one or the other")
    suffix, shape, pair_urls = params.get("suffix", ""), params.get("shape"), params.get("pair_urls")
    if not isinstance(suffix, str):
        raise ValueError(f"params.suffix must be a string such as '_nuclei', got {suffix!r}")
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2
                                  and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [y, x], two positive integers, got {shape!r}")
    if pair_urls is not None and not (isinstance(pair_urls, list) and pair_urls
                                      and all(isinstance(u, str) for u in pair_urls)):
        raise ValueError(f"params.pair_urls must be the list of urls of the paired image array, got {pair_urls!r}")
    if pair_urls is None and shape is None:
        raise ValueError("a GeoJSON file states no image size: set params.pair_urls to the urls of the raw array "
                         "this label pairs with (its first file, a TIFF, gives the grid, and its files give the "
                         "order of the planes), or params.shape: [y, x] for the planes in the urls' own order")
    if pair_urls is None and suffix:
        raise ValueError("params.suffix pairs the GeoJSON files with the images of params.pair_urls; without "
                         "pair_urls it has no use")
    jsons = _expand(src.urls, io, "the urls")
    voxel_size_nm = None
    if pair_urls is not None:
        images = _expand(pair_urls, io, "params.pair_urls")
        jsons = _paired(jsons, images, suffix)
        if shape is None:
            shape, voxel_size_nm = _tiff_grid(io, images[0])
    return _Polygons(io, jsons, (int(shape[0]), int(shape[1])), voxel_size_nm, classes, drop)
