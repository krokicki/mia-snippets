"""GeoJSON polygon annotations (a QuPath export: one FeatureCollection per image, Polygon or MultiPolygon features
in that image's pixel coordinates), members of a zip, whose images are somewhere else: in another zip, under the
GeoJSON's name without a suffix (`cell_geojsons.zip::cell_geojsons/<roi>_cell.geojson` for
`ROIs_png.zip::images/<roi>.png`). The url is the zip, `params.glob` chooses its GeoJSON members, and each is one
z plane.

`params.image` names the images as `<zip url>::<glob>`, the zip and glob the raw array is bound with. Its matches,
sorted by name, are the planes, so the planes are in the raw's order whatever the order of the GeoJSON names; each
plane's file is the GeoJSON whose stem is the image's stem plus `params.suffix`, and its grid is the size in the
image's PNG header. Without `image`, `params.shape` gives the grid and the planes follow the GeoJSON stems.

A pixel belongs to a feature when its centre lies inside the outline (even-odd rule, so the inner rings of a
polygon are holes); pixel (row r, column c) covers x in [c, c+1) and y in [r, r+1), as in QuPath. A feature that
crosses the edge of the grid is cut there. Without `classes` a feature is painted with its 1-based number in its
file (instance ids); with `classes`, with the 1-based position of its `properties.classification.name` in that
list (semantic ids). 0 is background.

The zips are read by range through `io.open`, so a plane costs the blocks its GeoJSON lies in and the block that
holds its image's first bytes; a zip already fetched whole is read in place. `open_array` reads the zips'
directories and the first plane's GeoJSON and PNG header; `read` gets the others.
"""
import json
import zipfile
from collections import Counter
from fnmatch import fnmatchcase

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
SHOWN = 8                                   # names an error lists before it only counts the rest
Rings = list[np.ndarray]                    # the rings of one feature, each (n, 2) float64 as x, y
Feature = tuple[int, str | None, Rings]     # 1-based number in the file, class name, rings
Member = tuple[str, str]                    # a zip's url and a member's name


def _stem(member: Member) -> str:
    """A member's name without its folders and last extension."""
    name = member[1].rpartition("/")[2]
    return name.rpartition(".")[0] or name


def _url(member: Member) -> str:
    return "::".join(member)


def _some(names: list[str]) -> str:
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all)" if len(names) > SHOWN else "")


def _parse(data: bytes, url: str) -> list[Feature]:
    """The features of one GeoJSON FeatureCollection with their rings; anything but (Multi)Polygon raises."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url}: not JSON ({e}); header={data[:8]!r}") from None
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection" or not isinstance(doc.get("features"), list):
        raise ValueError(f"{url}: not a GeoJSON FeatureCollection with a features list")
    out: list[Feature] = []
    for number, f in enumerate(doc["features"], 1):
        geom = f.get("geometry") if isinstance(f, dict) else None
        kind = geom.get("type") if isinstance(geom, dict) else None
        if kind not in ("Polygon", "MultiPolygon"):
            raise ValueError(f"{url}: feature {number} has geometry {kind!r}; only Polygon and MultiPolygon "
                             "enclose pixels and are read")
        polygons = [geom.get("coordinates")] if kind == "Polygon" else geom.get("coordinates")
        try:
            rings = [np.asarray(ring, dtype=np.float64)[:, :2] for polygon in polygons for ring in polygon]
            good = bool(rings) and all(r.ndim == 2 and r.shape[1] == 2 and len(r) >= 3 for r in rings)
        except (TypeError, ValueError, IndexError):
            good = False
        if not good or not all(np.isfinite(r).all() for r in rings):
            raise ValueError(f"{url}: feature {number}: coordinates are not rings of at least 3 finite x, y positions")
        props = f.get("properties")
        cls = props.get("classification") if isinstance(props, dict) else None
        name = cls.get("name") if isinstance(cls, dict) else cls       # QuPath: {"name": ..., "color": ...}
        out.append((number, name if isinstance(name, str) else None, rings))
    return out


def _fill(rings: Rings, height: int, width: int) -> tuple[int, int, np.ndarray]:
    """(row0, col0, mask) of the grid's pixels whose centres are inside the rings by the even-odd rule. On the
    centre line of each pixel row, the crossings with the rings' edges, sorted, bound the spans that are inside;
    rows and spans outside the grid are cut off."""
    a = np.concatenate(rings)
    b = np.concatenate([np.roll(r, -1, axis=0) for r in rings])     # each ring closed, whether or not the file
    down = (a[:, 1] <= b[:, 1])[:, None]                            # repeats its first position at the end
    (xa, ya), (xb, yb) = np.where(down, a, b).T, np.where(down, b, a).T     # every edge from its upper end
    row0 = int(np.clip(np.ceil(ya.min() - 0.5), 0, height))
    row1 = int(np.clip(np.ceil(yb.max() - 0.5), row0, height))
    col0 = int(np.clip(np.ceil(min(xa.min(), xb.min()) - 0.5), 0, width))
    col1 = int(np.clip(np.ceil(max(xa.max(), xb.max()) - 0.5), col0, width))
    # an edge crosses the centre line of row r when ya <= r + 0.5 < yb: half-open, so a vertex counts once and a
    # horizontal edge never
    first = np.clip(np.ceil(ya - 0.5), row0, row1).astype(np.int64)
    count = np.clip(np.ceil(yb - 0.5), row0, row1).astype(np.int64) - first
    edge = np.repeat(np.arange(len(count)), count)
    row = np.arange(len(edge)) - np.repeat(np.cumsum(count) - count, count) + first[edge]
    xa, ya, xb, yb = xa[edge], ya[edge], xb[edge], yb[edge]
    x = xa + (row + 0.5 - ya) * (xb - xa) / (yb - ya)
    order = np.lexsort((x, row))
    row, x = row[order], x[order]                                   # a row holds an even number of crossings
    # the pixels of a span from x[2i] to x[2i+1] are those whose centre c + 0.5 is at or after the first and
    # before the second
    start = np.clip(np.ceil(x[0::2] - 0.5), col0, col1).astype(np.int64) - col0
    stop = np.clip(np.ceil(x[1::2] - 0.5), col0, col1).astype(np.int64) - col0
    steps = np.zeros((row1 - row0, col1 - col0 + 1), dtype=np.int32)
    np.add.at(steps, (row[0::2] - row0, start), 1)
    np.add.at(steps, (row[0::2] - row0, stop), -1)
    return row0, col0, np.cumsum(steps, axis=1)[:, :col1 - col0] > 0


class _Zips:
    """The zips of one array by url, each opened once: by range, or staged whole where ranges will not do."""

    def __init__(self, io: IO):
        self._io = io
        self._open: dict[str, zipfile.ZipFile] = {}

    def get(self, url: str) -> zipfile.ZipFile:
        if url not in self._open:
            try:
                self._open[url] = zipfile.ZipFile(self._io.open(url))
            except NeedsFetch:          # a zip inside a zip, deflated, or a server without Range
                self._open[url] = zipfile.ZipFile(self._io.fetch(url))
        return self._open[url]

    def held(self, url: str) -> str:
        """What the zip holds, for an error: its folders with their file counts per extension."""
        names = [n.rpartition("/") for n in self.get(url).namelist() if not n.endswith("/")]
        held = Counter(f"{folder}/*{'.' + name.rpartition('.')[2] if '.' in name else ''}" for folder, _, name in names)
        return f"{url} holds (files per folder and extension): {dict(sorted(held.items())[:4 * SHOWN])}"

    def matches(self, url: str, pattern: str, what: str) -> list[Member]:
        """The members of the zip that `pattern` matches (fnmatch; `*` also crosses `/`), sorted by name, folder
        entries left out. None raises with what the zip holds."""
        found = sorted(n for n in self.get(url).namelist() if not n.endswith("/") and fnmatchcase(n, pattern))
        if not found:
            raise ValueError(f"{what} {pattern!r} matches no member of the zip; {self.held(url)}")
        return [(url, n) for n in found]

    def read(self, member: Member) -> bytes:
        return self.get(member[0]).read(member[1])      # inflated and CRC-checked by zipfile

    def png_size(self, member: Member) -> tuple[int, int]:
        """(height, width) from a PNG's IHDR, its first chunk: the first 33 bytes of the member, which inflate
        without the rest of it."""
        with self.get(member[0]).open(member[1]) as f:
            head = f.read(33)
        if len(head) < 24 or head[:8] != PNG or head[12:16] != b"IHDR":
            raise ValueError(f"{_url(member)}: not a PNG file: header={head[:8]!r}; the grid of a label plane is "
                             "read from the PNG header of its image (params.shape gives a grid without one)")
        return int.from_bytes(head[20:24], "big"), int.from_bytes(head[16:20], "big")


class _Polygons:
    def __init__(self, zips: _Zips, files: list[Member], images: list[Member] | None, shape: tuple[int, int] | None,
                 classes: list[str] | None):
        self._zips, self._files, self._images, self._classes = zips, files, images, classes
        self._plane_shape = shape if images is None else zips.png_size(images[0])
        self._last: tuple[int, np.ndarray] | None = None            # the last plane painted
        self._features_0 = self._features(0)                        # the first file is read and checked at open
        self.axes = ("z" if len(files) > 1 else "") + "yx"
        self.shape = ((len(files),) if len(files) > 1 else ()) + self._plane_shape
        self.dtype = np.dtype(np.uint16)
        self.voxel_size_nm = None
        self.access = "plane"           # one GeoJSON per z plane: any region of it costs the whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(k, slice(None)) for k in "yx")
        if "z" not in self.axes:
            return self._plane(0)[idx]
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._files))[sel])[idx]    # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._files))[sel]]
        if not planes:
            return np.empty((0,) + np.empty(self._plane_shape, self.dtype)[idx].shape, self.dtype)
        return np.stack(planes)

    def _features(self, k: int) -> list[Feature]:
        """The features of file k, or an error when they do not fit uint16 ids or `classes`, naming the classes of
        the file."""
        url = _url(self._files[k])
        features = _parse(self._zips.read(self._files[k]), url)
        if len(features) > np.iinfo(np.uint16).max:
            raise ValueError(f"{url}: {len(features)} features do not fit uint16 ids")
        if self._classes is not None:
            for number, name, _ in features:
                if name not in self._classes:
                    held = Counter("(none)" if n is None else n for _, n, _ in features)
                    raise ValueError(f"{url}: feature {number} has the class {name!r}, which is not in params.classes "
                                     f"{self._classes}; the classes of this file's features (properties."
                                     f"classification.name, with their feature counts): {dict(sorted(held.items()))}")
        return features

    def _plane(self, k: int) -> np.ndarray:
        """File k painted on the grid, which for a plane with an image must be the first image's."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = _url(self._files[k])
        features = self._features_0 if k == 0 else self._features(k)
        height, width = self._plane_shape
        if self._images is not None and k and (size := self._zips.png_size(self._images[k])) != self._plane_shape:
            raise ValueError(f"{_url(self._images[k])}: {size} (y, x) differs from the first image's, "
                             f"{self._plane_shape}; all planes of one array must have one grid")
        masks: list[tuple[int, int, int, int, np.ndarray]] = []
        for number, name, rings in features:
            lo, hi = np.min([r.min(0) for r in rings], 0), np.max([r.max(0) for r in rings], 0)
            if hi.min() <= 0 or lo[0] >= width or lo[1] >= height:
                raise ValueError(f"{url}: feature {number} spans x {lo[0]:g}..{hi[0]:g}, y {lo[1]:g}..{hi[1]:g}, "
                                 f"wholly outside its image's {width} x {height} pixels: the coordinates are not "
                                 "this image's pixels")
            row0, col0, mask = _fill(rings, height, width)
            value = number if self._classes is None else self._classes.index(name) + 1
            masks.append((-int(mask.sum()), value, row0, col0, mask))
        plane = np.zeros(self._plane_shape, dtype=self.dtype)
        for _, value, row0, col0, mask in sorted(masks, key=lambda m: m[0]):    # largest first: where features
            plane[row0:row0 + mask.shape[0], col0:col0 + mask.shape[1]][mask] = value   # overlap, the smaller is on top
        self._last = (k, plane)
        return plane


def _by_stem(members: list[Member], suffix: str, what: str) -> dict[str, Member]:
    """`members` by stem, the stem without `suffix`, in their order; a stem without the suffix, or one that two
    files have, raises."""
    odd = [m[1] for m in members if not _stem(m).endswith(suffix)]
    if odd:
        raise ValueError(f"params.suffix {suffix!r} does not end the name (without extension) of {len(odd)} of the "
                         f"{len(members)} {what} files: {_some(odd)}")
    out: dict[str, Member] = {}
    for m in members:
        stem = _stem(m)[:len(_stem(m)) - len(suffix)]
        if stem in out:
            raise ValueError(f"two {what} files have the name {stem!r}: {_url(out[stem])} and {_url(m)}")
        out[stem] = m
    return out


def open_array(src: Source, io: IO) -> Array:
    glob, image, suffix = src.params.get("glob"), src.params.get("image"), src.params.get("suffix", "")
    shape, classes = src.params.get("shape"), src.params.get("classes")
    if not isinstance(suffix, str):
        raise ValueError(f"params.suffix must be a string, e.g. '_cell', got {suffix!r}")
    if classes is not None and (not isinstance(classes, list) or not classes
                                or not all(isinstance(c, str) for c in classes) or len(set(classes)) != len(classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if (image is None) == (shape is None):
        raise ValueError("give either params.image, the images the GeoJSON files annotate as '<zip url>::<glob>' (e.g. "
                         "'https://host/images.zip::images/*.png': each file's grid is the size in its image's PNG "
                         "header), or params.shape, the grid as [height, width] (e.g. [1024, 1024]); got image="
                         f"{image!r}, shape={shape!r}")
    if image is None and (not isinstance(shape, list) or len(shape) != 2 or not all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
        raise ValueError(f"params.shape must be [height, width] in pixels, got {shape!r}")
    if image is not None and not (isinstance(image, str) and all(image.rpartition("::")[::2])):
        raise ValueError("params.image must be '<zip url>::<glob over its member names>', e.g. "
                         f"'https://host/images.zip::images/*.png', got {image!r}")
    if len(set(src.urls)) != len(src.urls):
        raise ValueError("the urls name the same zip twice")
    for url in src.urls:
        if "::" in url and not url.lower().endswith(".zip"):
            raise ValueError(f"{url}: a url is a zip, not a member of one: write the zip's url and choose its GeoJSON "
                             "members with params.glob. The harness fetches every binding url, and a zip is one "
                             "download where a member glob is one request per file")
    zips = _Zips(io)
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob is required: an fnmatch pattern over the zip's member names that chooses its "
                         f"GeoJSON files, e.g. 'cell_geojsons/*_cell.geojson'; {zips.held(src.urls[0])}")
    files = _by_stem([m for url in src.urls for m in zips.matches(url, glob, "params.glob")], suffix, "GeoJSON")
    if image is None:
        return _Polygons(zips, [files[stem] for stem in sorted(files)], None, (shape[0], shape[1]), classes)
    images = _by_stem(zips.matches(*image.rpartition("::")[::2], "params.image's pattern"), "", "image")
    bare, unread = [s for s in images if s not in files], [s for s in files if s not in images]
    if bare or unread:
        raise ValueError(
            f"params.image {image!r} matches {len(images)} images and params.glob {glob!r} {len(files)} GeoJSON files, "
            f"which pair by name (image name + params.suffix {suffix!r} = GeoJSON name, extensions aside) for "
            f"{len(images) - len(bare)}. "
            + (f"Images without a GeoJSON file: {_some([images[s][1] for s in bare])}. " if bare else "")
            + (f"GeoJSON files without an image: {_some([files[s][1] for s in unread])}. " if unread else "")
            + "Choose the suffix, or globs that match the same set")
    return _Polygons(zips, [files[stem] for stem in images], list(images.values()), None, classes)   # image order
