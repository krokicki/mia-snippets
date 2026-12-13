"""GeoJSON polygon annotations (a QuPath export: one FeatureCollection per image, Polygon or MultiPolygon features
in that image's pixel coordinates, the class in properties.classification.name), chosen by glob among the members
of a zip (or an HTTP directory, or listed one by one), one file per z plane, painted on the grid of the TIFF each
file annotates. The TIFFs are named by `params.image`, a glob url of their own, so they may lie in another zip.

A GeoJSON belongs to the image of its name: the file name without folder and extension, less `params.suffix`
(`_nuclei` pairs `<roi>_nuclei.geojson` with `<roi>.tif` or `<roi>.tiff`). The planes are in the order the images
sort in, which is the order of a raw bound by the same glob. Without `classes` a feature is painted with its
1-based number in its file (instance ids, uint32); with `classes` with the 1-based position of its class in that
list (semantic ids, uint8). 0 is background.

`open_array` reads the zip directories, the first GeoJSON and the header of its TIFF; with `classes` it reads
every GeoJSON, because the list must hold every class of every file. GeoJSONs that are members of one zip are read
from the zip by range, those that lie together in one request. `read` parses the GeoJSON of the plane it is asked
for and fills the polygons that reach the region asked for. See README.md.
"""
import json
from collections import Counter
from typing import BinaryIO
from zipfile import ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, HostNotAllowed, NeedsFetch, Source

SPEC_VERSION = 1

GAP = 1 << 20           # members closer together than io's 1 MiB blocks are read in one piece ...
RUN = 16 << 20          # ... of at most this many bytes (io asks for a piece in requests of 8 MiB)
SLACK = 64              # allowed for a local header's extra field beyond the directory's copy of it
OUTSIDE = 1.0           # pixels an outline may reach beyond its image before the pairing is refused
SHOWN = 40              # classes or folders listed in an error before it is cut
NAMED = 5               # file names listed in an error before it is cut
TIFF = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")

Rings = list[np.ndarray]                                    # the rings of one feature, each (n, 2) float64 as x, y
# a feature: its 1-based number in its file, its class name, its rings, (x min, y min, x max, y max), its area
Feature = tuple[int, str | None, Rings, tuple[float, float, float, float], float]


def _split(url: str) -> tuple[str, str | None]:
    """(container, member or None) of `<zip url>::<member>`, cut where io cuts it: at the first `::` of the path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _stem(url: str) -> str:
    """A file's name without folder and extension."""
    name = _name(url)
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _whole(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


class _Files:
    """The bytes of the GeoJSON files. Members of a zip are read from the zip itself, by range: `io.fetch` of a
    member is one request, and a host that limits requests (Zenodo) makes a job wait for each, so a plane a
    request would not let 200 planes be read. A zip's wanted members are grouped into runs, members that lie within
    GAP of each other, up to RUN bytes; the first read of a member reads its whole run in one piece, which io keeps
    in its block cache, and the members are inflated from there (zipfile checks their CRC). A zip that cannot be
    read so (a deflated inner zip, a server without Range, a job without network that has the members in its
    cache) and a plain url are read file by file through io."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        self._zips: dict[str, tuple[ZipFile, BinaryIO, list[list[int]]] | None] = {}

    def _zip(self, container: str) -> tuple[ZipFile, BinaryIO, list[list[int]]] | None:
        if container not in self._zips:
            try:
                f = self._io.open(container)
                zf = ZipFile(f)                     # reads the zip's directory
            except (NeedsFetch, HostNotAllowed):    # no ranges, or no network: file by file, from io's cache
                self._zips[container] = None
                return None
            infos = sorted((zf.getinfo(m) for c, m in map(_split, self._urls) if c == container and m is not None),
                           key=lambda i: i.header_offset)
            runs: list[list[int]] = []              # [start, end, 1 once read], in the zip's order
            for info in infos:
                end = info.header_offset + self._span(info)
                if runs and info.header_offset - runs[-1][1] < GAP and end - runs[-1][0] <= RUN:
                    runs[-1][1] = max(runs[-1][1], end)
                else:
                    runs.append([info.header_offset, end, 0])
            self._zips[container] = (zf, f, runs)
        return self._zips[container]

    @staticmethod
    def _span(info: ZipInfo) -> int:
        return 30 + len(info.filename.encode()) + len(info.extra) + SLACK + info.compress_size

    def read(self, k: int) -> bytes:
        url = self._urls[k]
        container, member = _split(url)
        opened = self._zip(container) if member is not None else None
        if opened is None:
            return _whole(self._io, url)
        zf, f, runs = opened
        info = zf.getinfo(member)
        for run in runs:
            if run[0] <= info.header_offset < run[1] and not run[2]:
                f.seek(run[0])
                f.read(run[1] - run[0])             # one piece; zipfile's reads below are served from io's blocks
                run[2] = 1
        return zf.read(info)


def _document(data: bytes, url: str) -> list:
    """The features of a GeoJSON text: those of a FeatureCollection, a bare list of features, or one Feature."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{url}: not JSON ({e}); header={data[:8]!r}") from None
    if isinstance(doc, dict) and doc.get("type") == "FeatureCollection" and isinstance(doc.get("features"), list):
        return doc["features"]
    if isinstance(doc, dict) and doc.get("type") == "Feature":
        return [doc]
    if isinstance(doc, list):
        return doc
    raise ValueError(f"{url}: not a GeoJSON FeatureCollection, list of features or Feature")


def _class(feature: object) -> str | None:
    """A feature's QuPath class: properties.classification.name, or a classification that is a plain string."""
    props = feature.get("properties") if isinstance(feature, dict) else None
    cls = props.get("classification") if isinstance(props, dict) else None
    name = cls.get("name") if isinstance(cls, dict) else cls
    return name if isinstance(name, str) else None


def _area(ring: np.ndarray) -> float:
    x, y = ring[:, 0], ring[:, 1]
    return abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))) / 2


def _features(data: bytes, url: str) -> list[Feature]:
    """The features of one file with their rings; anything but a Polygon or MultiPolygon raises."""
    out: list[Feature] = []
    for number, f in enumerate(_document(data, url), 1):
        geom = f.get("geometry") if isinstance(f, dict) else None
        kind = geom.get("type") if isinstance(geom, dict) else None
        if kind not in ("Polygon", "MultiPolygon"):
            raise ValueError(f"{url}: feature {number} has geometry {kind!r}; only Polygon and MultiPolygon "
                             "enclose pixels and are read")
        polygons = [geom.get("coordinates")] if kind == "Polygon" else geom.get("coordinates")
        try:
            parts = [[np.asarray(ring, dtype=np.float64)[:, :2] for ring in polygon] for polygon in polygons]
            rings = [r for part in parts for r in part]
            good = bool(rings) and all(r.ndim == 2 and r.shape[1] == 2 and len(r) >= 3 and np.isfinite(r).all()
                                       for r in rings)
        except (TypeError, ValueError, IndexError):
            good = False
        if not good:
            raise ValueError(f"{url}: feature {number}: coordinates are not rings of at least 3 finite x, y positions")
        lo, hi = np.min([r.min(0) for r in rings], 0), np.max([r.max(0) for r in rings], 0)
        # a polygon's first ring is its outline and the others are its holes
        area = sum(_area(part[0]) - sum(_area(r) for r in part[1:]) for part in parts if part)
        out.append((number, _class(f), rings, (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1])), area))
    return out


def _fill(rings: Rings, y0: int, y1: int, x0: int, x1: int) -> tuple[int, int, np.ndarray] | None:
    """(row, column, mask) of the pixels of rows [y0, y1) and columns [x0, x1) whose centres are inside the rings
    by the even-odd rule, the mask's corner being pixel (row, column); None when there are none. Per pixel row, the
    crossings of the row's centre line with every edge, sorted, bound the spans that are inside."""
    xa = np.concatenate([r[:, 0] for r in rings])
    ya = np.concatenate([r[:, 1] for r in rings])
    xb = np.concatenate([np.roll(r[:, 0], -1) for r in rings])      # each ring closed, whether or not the file
    yb = np.concatenate([np.roll(r[:, 1], -1) for r in rings])      # repeats its first position at the end
    slanted = ya != yb                                              # a horizontal edge crosses no centre line
    xa, ya, xb, yb = xa[slanted], ya[slanted], xb[slanted], yb[slanted]
    flip = ya > yb
    xa, xb, ya, yb = np.where(flip, xb, xa), np.where(flip, xa, xb), np.where(flip, yb, ya), np.where(flip, ya, yb)
    # an edge crosses the centre line of row r when ya <= r + 0.5 < yb (half-open, so a vertex counts once)
    first = np.clip(np.ceil(ya - 0.5), y0, y1).astype(np.int64)
    n = np.clip(np.ceil(yb - 0.5), y0, y1).astype(np.int64) - first
    if not n.any():
        return None
    edge = np.repeat(np.arange(len(n)), n)
    row = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n) + first[edge]
    cross = xa[edge] + (row + 0.5 - ya[edge]) * ((xb - xa) / (yb - ya))[edge]
    col = np.clip(np.ceil(cross - 0.5), x0, x1).astype(np.int64)    # the first column with its centre at or right
    order = np.lexsort((col, row))                                  # of the crossing, kept within the region
    row, col = row[order], col[order]
    start, stop, row = col[0::2], col[1::2], row[0::2]              # every row holds an even number of crossings
    inside = stop > start
    if not inside.any():
        return None
    start, stop, row = start[inside], stop[inside], row[inside]
    top, left = int(row.min()), int(start.min())
    edges = np.zeros((int(row.max()) - top + 1, int(stop.max()) - left + 1), dtype=np.int32)
    np.add.at(edges, (row - top, start - left), 1)
    np.add.at(edges, (row - top, stop - left), -1)
    return top, left, np.cumsum(edges, axis=1)[:, :-1] > 0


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


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(height, width) of a TIFF's first page, from its header: by range, or of the staged file when the file is
    a deflated member (the entry in io's cache that a raw reading the image uses)."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        fh = open(io.fetch(url), "rb")
    with fh:
        head = fh.read(4)
        if head not in TIFF:
            raise ValueError(f"{url}: not a TIFF file: header={head!r}; the grid of a label plane is read from "
                             "the TIFF header of its image")
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            return int(page.imagelength), int(page.imagewidth)


class _Polygons:
    def __init__(self, io: IO, pairs: list[tuple[str, str]], classes: list[str | None] | None):
        self._io, self._pairs, self._classes = io, pairs, classes
        self._files = _Files(io, [geojson for geojson, _ in pairs])
        self._last: tuple[int, list[Feature]] | None = None         # the last file parsed
        self.axes = ("z" if len(pairs) > 1 else "") + "yx"
        self._plane_shape = _grid(io, pairs[0][1])
        self.shape = ((len(pairs),) if len(pairs) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint32 if classes is None else np.uint8)
        self.voxel_size_nm = None       # GeoJSON carries none
        self.access = "plane"           # one GeoJSON per z plane: any region of it costs the whole file
        if classes is not None:
            self._check_classes()
        self._load(0)                   # the first file is checked at open

    def _check_classes(self) -> None:
        """Every class of every file must be in params.classes: an id that a later plane cannot be given would
        fail that plane's read, long after the binding passed."""
        features: Counter[str | None] = Counter()
        files: Counter[str | None] = Counter()
        for k, (url, _) in enumerate(self._pairs):
            names = Counter(_class(f) for f in _document(self._files.read(k), url))
            features.update(names)
            files.update(names.keys())
        missing = [c for c in features if c not in self._classes]
        if missing:
            def told(names: list[str | None]) -> str:
                return _cut([f"{c!r} ({features[c]} features in {files[c]} files)"
                             for c in sorted(names, key=lambda c: (c is None, c or ""))])
            raise ValueError(f"params.classes {self._classes} lacks {len(missing)} of the {len(features)} classes "
                             f"the {len(self._pairs)} GeoJSON files use: {_cut([repr(c) for c in missing])}. They "
                             f"use {told(list(features))} (None: a feature without classification, listed as "
                             "null). List every one of them, in class id order; a listed class that a file lacks "
                             "is fine")

    def _load(self, k: int) -> list[Feature]:
        """The features of file k, checked against the grid of its own image, in the order they are painted."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url, image = self._pairs[k]
        features = _features(self._files.read(k), url)
        height, width = size = self._plane_shape if k == 0 else _grid(self._io, image)
        if size != self._plane_shape:
            raise ValueError(f"{image}: {size} (y, x) differs from the first image's, {self._plane_shape}; all "
                             "planes of one array must have one grid")
        for number, name, _, (xmin, ymin, xmax, ymax), _ in features:
            if min(xmin, ymin) < -OUTSIDE or xmax > width + OUTSIDE or ymax > height + OUTSIDE:
                raise ValueError(f"{url}: feature {number} spans x {xmin:g}..{xmax:g}, y {ymin:g}..{ymax:g}, "
                                 f"outside the {width} x {height} pixels of {_name(image)}: the coordinates are "
                                 "not this image's pixels")
            if self._classes is not None and name not in self._classes:
                raise ValueError(f"{url}: feature {number} has classification {name!r}, which is not in "
                                 f"params.classes {self._classes}")
        # largest first, so that where features overlap the smaller is on top (the later of two equal ones)
        features.sort(key=lambda f: -f[4])
        self._last = (k, features)
        return features

    def _plane(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region of plane k: only the features whose bounding box reaches it are filled."""
        height, width = self._plane_shape
        y0, y1, yi = _span(region.get("y", slice(None)), height)
        x0, x1, xi = _span(region.get("x", slice(None)), width)
        out = np.zeros((y1 - y0, x1 - x0), dtype=self.dtype)
        if out.size:
            for number, name, rings, (xmin, ymin, xmax, ymax), _ in self._load(k):
                if xmax <= x0 or xmin >= x1 or ymax <= y0 or ymin >= y1:
                    continue
                hit = _fill(rings, y0, y1, x0, x1)
                if hit is not None:
                    top, left, mask = hit
                    value = number if self._classes is None else self._classes.index(name) + 1
                    out[top - y0:top - y0 + mask.shape[0], left - x0:left - x0 + mask.shape[1]][mask] = value
        return np.array(out[yi][..., xi])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if "z" not in self.axes:
            return self._plane(0, region)
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._pairs))[sel], region)    # IndexError when out of range, like numpy
        planes = [self._plane(k, region) for k in range(len(self._pairs))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, np.bool_)[
                tuple(region.get(a, slice(None)) for a in "yx")].shape, self.dtype)
        return np.stack(planes)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files; other urls pass through."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _images(io: IO, image: str) -> list[str]:
    """The files `params.image` stands for, sorted as io sorts a glob; an error that says what the container
    holds when it matches none."""
    try:
        return io.expand(image)
    except ValueError as e:
        container, member = _split(image)
        if member is None:
            raise
        kinds = Counter((n.rsplit("/", 1)[0] + "/" if "/" in n else "") + "*"
                        + ("." + n.rsplit(".", 1)[1] if "." in n.rsplit("/", 1)[-1] else "")
                        for n in io.list(container) if not n.endswith("/"))
        raise ValueError(f"params.image {image!r}: {e}. {container} holds "
                         f"{_cut([f'{k!r} ({v})' for k, v in sorted(kinds.items())])}") from None


def _pair(urls: list[str], images: list[str], suffix: str) -> list[tuple[str, str]]:
    """(GeoJSON, its image) for every GeoJSON, in the images' order."""
    by_stem: dict[str, str] = {}
    for image in images:
        if by_stem.setdefault(_stem(image), image) != image:
            raise ValueError(f"params.image matches two files of one name, {by_stem[_stem(image)]} and {image}; "
                             "a GeoJSON is paired with its image by name, so narrow the pattern")
    order = {image: k for k, image in enumerate(images)}
    pairs: dict[str, str] = {}
    unnamed: list[str] = []
    orphans: list[str] = []
    for url in urls:
        stem = _stem(url)
        if suffix and not stem.endswith(suffix):
            unnamed.append(_name(url))
            continue
        image = by_stem.get(stem[:len(stem) - len(suffix)])
        if image is None:
            orphans.append(_name(url))
        elif pairs.setdefault(image, url) != url:
            raise ValueError(f"{pairs[image]} and {url} both belong to {image}; one array has one GeoJSON per image")
    if unnamed:
        raise ValueError(f"params.suffix {suffix!r} is not the end of the name (without extension) of {len(unnamed)} "
                         f"of the {len(urls)} GeoJSON files: {_cut(unnamed, NAMED)}")
    if orphans:
        raise ValueError(f"{len(orphans)} of the {len(urls)} GeoJSON files have no image of their name (without "
                         f"extension, less params.suffix {suffix!r}) among the {len(images)} files of params.image: "
                         f"{_cut(orphans, NAMED)}. The images are named "
                         f"{_cut([_name(i) for i in images], NAMED)}. Set "
                         "params.suffix to what a GeoJSON's name carries after its image's, e.g. '_nuclei' for "
                         "<name>_nuclei.geojson beside <name>.tif")
    return sorted(((url, image) for image, url in pairs.items()), key=lambda p: order[p[1]])


def open_array(src: Source, io: IO) -> Array:
    image, suffix, classes = src.params.get("image"), src.params.get("suffix", ""), src.params.get("classes")
    if not isinstance(image, str) or not image:
        raise ValueError("params.image is required: the url of the TIFF images the GeoJSON files annotate, written "
                         "as a binding url, usually a glob (the raw's own url, e.g. 'https://host/images.zip::"
                         f"images/*.tif*'); got {image!r}")
    if not isinstance(suffix, str):
        raise ValueError(f"params.suffix must be a string, e.g. '_nuclei', got {suffix!r}")
    if classes is not None and (not isinstance(classes, list) or len(classes) > 255
                                or not all(c is None or isinstance(c, str) for c in classes)
                                or len(set(classes)) != len(classes)):
        raise ValueError("params.classes must be a list of at most 255 distinct class names (null for features "
                         f"without classification), got {classes!r}")
    return _Polygons(io, _pair(_expand(src.urls, io), _images(io, image), suffix), classes)
