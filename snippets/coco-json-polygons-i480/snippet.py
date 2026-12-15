"""COCO segmentation JSON as label planes: the polygons a COCO file holds for each image the urls name, rasterised
on that image's grid, one image per z plane. The grid is the `height` and `width` the COCO file states for the
image and, where its `images` entry states none (absent, null, or 0 as some exporters write), the size in the
image's own PNG or JPEG header.

The urls are the annotated IMAGES (plain urls, zip members or globs), the same urls and order as the raw array
they label, so plane k of both is the k-th image. Each image's annotations come from the COCO file
`params.annotations` names relative to the image's folder (default `_annotations.coco.json` beside it, the
Roboflow export layout): its `images` entry whose `file_name` ends in the image's name, and the `annotations`
with that entry's `image_id` (`segmentation`: a list of rings `[x0, y0, x1, y1, ...]` in pixels of the image).
Pixel (y, x) holds, for the annotation enclosing its centre, its 1-based number among the image's annotations
(ids: instance) or its COCO category id (ids: semantic), 0 where none does.

`open_array` reads the COCO files and, when entries state no size, the header of the first such image. The header
of every other such image is read when its plane is first read, and a size that is not the array's raises there.
An image whose entry states its size is never requested. `read` otherwise only draws.
"""
import json
import math
import zlib
from typing import BinaryIO
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

IDS = ("instance", "semantic")
ANNOTATIONS = "_annotations.coco.json"
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
JPEG_FRAME = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}       # SOFn: the segment that states the frame's size
JPEG_BARE = set(range(0xD0, 0xD8)) | {0x01}                     # markers without a length (RSTn, TEM)
CHUNK = 1 << 16

Grid = tuple[int, int]                                  # (Y, X)
Ring = tuple[tuple[float, ...], tuple[float, ...]]      # xs, ys
Shape = tuple[Ring, ...]                                # one object: the rings of one annotation
Plane = tuple[str, Grid | None, tuple[tuple[int, Shape], ...]]  # url, stated (Y, X) or None, (value, shape)s


def _bytes(io: IO, url: str) -> bytes:
    try:
        with io.open(url) as f:
            return f.read()
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).read_bytes()


def _split(url: str) -> tuple[str, list[str]]:
    """(root, path steps) of a file url: the root is `<zip url>::` for a member, `<scheme>://<host>/` otherwise."""
    root, sep, path = url.rpartition("::")
    if sep:
        return root + sep, path.split("/")
    scheme, sep, rest = url.partition("://")
    host, _, path = rest.partition("/")
    return f"{scheme}{sep}{host}/", path.split("/")


def _beside(url: str, relative: str) -> str:
    """The url of `relative` (a path with `..` steps allowed) seen from the folder of the file `url`."""
    root, steps = _split(url)
    steps = [s for s in steps[:-1] if s]
    for step in relative.split("/"):
        if step == "..":
            if not steps:
                raise ValueError(f"params.annotations {relative!r} leaves the top folder of {url}")
            steps.pop()
        elif step not in ("", "."):
            steps.append(step)
    return root + "/".join(steps)


def _coco_bytes(io: IO, where: str, image: str, relative: str) -> bytes:
    """The COCO file at `where`. One that is no member of its zip raises with the zip's .json members, which is
    what `params.annotations` is chosen from."""
    try:
        return _bytes(io, where)
    except KeyError:
        container, sep, member = where.rpartition("::")
        if not sep:
            raise
        offers = sorted(n for n in io.list(container) if n.lower().endswith(".json"))
        raise ValueError(f"params.annotations {relative!r}, seen from the folder of {image}, is {member!r}, "
                         f"which is no member of {container}; its .json members are {offers[:50]}"
                         f"{' ...' if len(offers) > 50 else ''}. Give the path relative to the images' folder "
                         "(`..` steps up)") from None


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _pixels(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _rings(annotation: dict, where: str) -> Shape:
    """The rings of one annotation's `segmentation`."""
    seg = annotation.get("segmentation")
    if isinstance(seg, dict):
        raise ValueError(f"{where}: the segmentation is a run-length mask (RLE), not polygons; this snippet "
                         "reads polygon segmentations only")
    if not isinstance(seg, list) or not seg:
        raise ValueError(f"{where}: no polygon in `segmentation` ({seg!r}); a box-only annotation is not a "
                         "segmentation and this snippet does not fill boxes")
    out = []
    for ring in seg:
        if not (isinstance(ring, list) and len(ring) >= 6 and len(ring) % 2 == 0 and all(map(_number, ring))):
            raise ValueError(f"{where}: a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more points "
                             f"of finite numbers, got {str(ring)[:80]}")
        out.append((tuple(float(v) for v in ring[0::2]), tuple(float(v) for v in ring[1::2])))
    return tuple(out)


class _Coco:
    """One parsed COCO file: its categories, its images by file name, and its annotations by image id."""

    def __init__(self, data: bytes, url: str):
        self.url = url
        try:
            doc = json.loads(data.decode("utf-8-sig"))
        except ValueError as e:
            raise ValueError(f"{url}: not JSON: {e}") from None
        if not (isinstance(doc, dict) and all(isinstance(doc.get(k), list) and all(isinstance(e, dict) for e in doc[k])
                                              for k in ("images", "annotations", "categories"))):
            raise ValueError(f"{url}: not a COCO file: it needs the lists `images`, `annotations` and `categories`")
        self.categories: dict[int, str] = {}
        for c in doc["categories"]:
            if not (isinstance(c.get("id"), int) and isinstance(c.get("name"), str)) or c["id"] in self.categories:
                raise ValueError(f"{url}: a category needs an integer `id` of its own and a `name`, got {c!r}")
            self.categories[c["id"]] = c["name"]
        self.images: dict[str, list[dict]] = {}
        for im in doc["images"]:
            if not isinstance(im.get("file_name"), str):
                raise ValueError(f"{url}: an `images` entry has no `file_name`: {str(im)[:120]}")
            self.images.setdefault(im["file_name"].rpartition("/")[2], []).append(im)
        self.annotations: dict[object, list[dict]] = {}
        for a in doc["annotations"]:
            self.annotations.setdefault(a.get("image_id"), []).append(a)

    def chosen(self, names: list[str] | None) -> set[int]:
        """The ids of the categories named (all of them without names); a name must be exactly one category's."""
        if names is None:
            return set(self.categories)
        ids = set()
        for name in names:
            found = [i for i, n in self.categories.items() if n == name]
            if len(found) != 1:
                raise ValueError(f"{self.url}: params.categories names {name!r}, which is the name of "
                                 f"{len(found)} categories; the file has {sorted(self.categories.items())}")
            ids.add(found[0])
        return ids

    def plane(self, url: str, chosen: set[int], ids: str) -> Plane:
        """The grid the file states for the image `url` (None when it states none) and the (value, rings) of
        every annotation of a chosen category of that image."""
        name = _split(url)[1][-1]
        entries = self.images.get(name, [])
        if len(entries) != 1:
            raise ValueError(f"{url}: {len(entries)} `images` entries of {self.url} have the file name {name!r} "
                             f"(it lists {sum(map(len, self.images.values()))} images); a plane needs exactly one")
        im = entries[0]
        stated = (im["height"], im["width"]) if _pixels(im.get("height")) and _pixels(im.get("width")) else None
        shapes = []
        for a in self.annotations.get(im.get("id"), []):
            category = a.get("category_id")
            if category not in self.categories:
                raise ValueError(f"{self.url}: annotation {a.get('id')!r} of {name!r} has category_id {category!r}, "
                                 f"which is none of the file's categories {sorted(self.categories.items())}")
            if category not in chosen:
                continue
            value = len(shapes) + 1 if ids == "instance" else category
            if not 1 <= value <= 65535:
                raise ValueError(f"{self.url}: {name!r} needs the id {value} "
                                 f"({'its annotation number' if ids == 'instance' else 'a COCO category id'}), "
                                 "outside 1..65535: 0 is background and the array is uint16")
            shapes.append((value, _rings(a, f"{self.url}: annotation {a.get('id')!r} of {name!r}")))
        return url, stated, tuple(shapes)


def _header_grid(f: BinaryIO, url: str) -> Grid:
    """(height, width) a PNG's IHDR chunk or a JPEG's frame header states, reading `f` from its start no further
    than that."""
    data = f.read(64)

    def more(n: int) -> bool:
        """Have `n` bytes of the file, when it is that long."""
        nonlocal data
        while len(data) < n:
            piece = f.read(max(CHUNK, n - len(data)))
            if not piece:
                return False
            data += piece
        return True

    if data[:8] == PNG:
        # signature, then the IHDR chunk: length 13, type, width, height (big-endian), 5 more bytes, CRC
        if len(data) < 33 or data[8:16] != b"\x00\x00\x00\rIHDR":
            raise ValueError(f"{url}: a PNG whose first chunk is not IHDR (starts {data[:24]!r})")
        if zlib.crc32(data[12:29]) != int.from_bytes(data[29:33], "big"):
            raise ValueError(f"{url}: the PNG's IHDR chunk fails its CRC; the header is damaged")
        grid = int.from_bytes(data[20:24], "big"), int.from_bytes(data[16:20], "big")
    elif data[:2] == JPEG:
        at = 2
        while True:     # segments: FF, marker, and a 2-byte length that counts itself (none after a bare marker)
            if not more(at + 4):
                raise ValueError(f"{url}: a JPEG that ends before a frame header (SOF) states its size")
            if data[at] != 0xFF:
                raise ValueError(f"{url}: not a JPEG marker at byte {at} ({data[at:at + 2]!r})")
            marker = data[at + 1]
            if marker == 0xFF:              # a fill byte before the marker
                at += 1
            elif marker in JPEG_BARE:
                at += 2
            elif marker in JPEG_FRAME:      # length, sample precision, height, width
                if not more(at + 9):
                    raise ValueError(f"{url}: a JPEG cut short inside its frame header")
                grid = int.from_bytes(data[at + 5:at + 7], "big"), int.from_bytes(data[at + 7:at + 9], "big")
                break
            elif marker in (0xDA, 0xD9):    # the scan or the end, and no frame header before it
                raise ValueError(f"{url}: a JPEG without a frame header (SOF) before its image data")
            else:
                at += 2 + int.from_bytes(data[at + 2:at + 4], "big")
    else:
        raise ValueError(f"{url}: neither a PNG nor a JPEG (starts {data[:8]!r}), and its COCO entry states no "
                         "`height` and `width`; this snippet takes an image's size from a PNG or JPEG header only")
    if grid[0] < 1 or grid[1] < 1:
        raise ValueError(f"{url}: its header states {grid[0]} rows x {grid[1]} columns, not an image size")
    return grid


def _image_grid(io: IO, url: str, zips: dict[str, ZipFile]) -> Grid:
    """(height, width) the image at `url` states in its own header. Only the file's start is read: by range for
    a plain url or a stored zip member; for a deflated member the start of its stream is inflated through range
    reads of the zip, which a raw reader that reads the same zip by range has cached. A host that serves no
    ranges has the file staged whole."""
    try:
        with io.open(url) as f:
            return _header_grid(f, url)
    except NeedsFetch:
        pass
    container, sep, member = url.rpartition("::")
    if sep:
        try:
            if container not in zips:
                zips[container] = ZipFile(io.open(container))
            with zips[container].open(member) as f:
                return _header_grid(f, url)
        except NeedsFetch:
            pass
    with io.fetch(url).open("rb") as f:
        return _header_grid(f, url)


def _fill(shape: Shape, grid: Grid) -> tuple[int, int, np.ndarray]:
    """(y0, x0, mask) of one annotation inside the grid: mask[j, i] is True when the centre (x0 + i + 0.5,
    y0 + j + 0.5) of pixel (y0 + j, x0 + i) is inside one of its rings, each closed and filled by the even-odd
    rule. The mask spans the rings' bounding box, cut to the grid."""
    xs, ys = [x for ring in shape for x in ring[0]], [y for ring in shape for y in ring[1]]
    x0, x1 = max(0, math.floor(min(xs))), min(grid[1], math.ceil(max(xs)))
    y0, y1 = max(0, math.floor(min(ys))), min(grid[0], math.ceil(max(ys)))
    mask = np.zeros((max(0, y1 - y0), max(0, x1 - x0)), bool)
    cx = np.arange(x0, x0 + mask.shape[1]) + 0.5
    for xs, ys in shape:
        inside = np.zeros_like(mask)
        for xa, ya, xb, yb in zip(xs, ys, xs[1:] + xs[:1], ys[1:] + ys[:1]):
            # the rows whose centre the edge spans, of those in the mask
            r0, r1 = max(y0, math.ceil(min(ya, yb) - 0.5)), min(y1, math.ceil(max(ya, yb) - 0.5))
            if r0 < r1:
                cross = xa + (xb - xa) * (np.arange(r0, r1) + 0.5 - ya) / (yb - ya)
                inside[r0 - y0:r1 - y0] ^= cx[None, :] < cross[:, None]
        mask |= inside
    return y0, x0, mask


def _paint(shapes: tuple[tuple[int, Shape], ...], grid: Grid) -> np.ndarray:
    """The annotations painted with their values; the ones covering more pixels first, so where two overlap the
    smaller is on top (file order breaks ties). 0 is background."""
    out = np.zeros(grid, np.uint16)
    masks = []
    for value, shape in shapes:
        y0, x0, mask = _fill(shape, grid)
        masks.append((int(mask.sum()), value, y0, x0, np.packbits(mask, axis=1), mask.shape[1]))
    for _, value, y0, x0, packed, nx in sorted(masks, key=lambda m: -m[0]):
        mask = np.unpackbits(packed, axis=1, count=nx).view(bool)
        out[y0:y0 + mask.shape[0], x0:x0 + nx][mask] = value
    return out


def _sizes(counts: dict[Grid, int]) -> str:
    return ", ".join(f"{y}x{x} (height x width): {n}" for (y, x), n in sorted(counts.items(), key=lambda c: -c[1]))


class _Planes:
    """One image per z plane (no z axis when there is one image), uint16 ids on the images' grid."""

    def __init__(self, planes: list[Plane], grid: Grid, measure: dict[int, str], io: IO, zips: dict[str, ZipFile]):
        self._planes, self._grid = planes, grid
        self._measure = measure         # plane -> image url: the planes whose size no one has stated yet
        self._io, self._zips = io, zips
        self._last: tuple[int, np.ndarray] | None = None
        self.axes = "zyx" if len(planes) > 1 else "yx"
        self.shape = ((len(planes),) if len(planes) > 1 else ()) + grid
        self.dtype = np.dtype("uint16")
        self.access = "plane"           # a y/x region costs the drawing of its whole image
        self.voxel_size_nm = None       # a COCO file states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = (region.get("y", slice(None)), region.get("x", slice(None)))
        if "z" not in self.axes:
            return self._plane(0)[inner]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._planes))[z])[inner]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._planes))[z]]
        if not planes:
            return np.zeros((0,) + np.zeros(self._grid, bool)[inner].shape, self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            if k in self._measure:      # its COCO entry states no size: the image's own header must give the grid
                got = _image_grid(self._io, self._measure[k], self._zips)
                if got != self._grid:
                    raise ValueError(f"{self._measure[k]}: its COCO entry states no `height` and `width`, and its "
                                     f"own header states {got[0]}x{got[1]} (height x width), but the array is "
                                     f"{self._grid[0]}x{self._grid[1]}; all images of one array must have one "
                                     "size, so bind the images of each size as an array of their own")
                del self._measure[k]
            self._last = (k, _paint(self._planes[k][2], self._grid))
        return self._last[1]


def open_array(src: Source, io: IO) -> Array:
    annotations, names = src.params.get("annotations", ANNOTATIONS), src.params.get("categories")
    ids = src.params.get("ids", "instance")
    if ids not in IDS:
        raise ValueError(f"params.ids must be one of {IDS}, got {ids!r}")
    if not isinstance(annotations, str) or not annotations.rpartition("/")[2] or "::" in annotations \
            or annotations.startswith("/"):
        raise ValueError("params.annotations must be the path of the COCO file relative to the folder of each "
                         f"image, got {annotations!r}")
    if names is not None and not (isinstance(names, list) and names and len(set(names)) == len(names)
                                  and all(isinstance(n, str) and n for n in names)):
        raise ValueError(f"params.categories must be a list of distinct COCO category names, got {names!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError("the urls match no file")
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    files: dict[str, _Coco] = {}
    chosen: dict[str, set[int]] = {}
    planes = []
    for url in urls:
        where = _beside(url, annotations)
        if where == url:
            raise ValueError(f"{url} is the COCO file itself; the urls are the annotated images")
        if where not in files:
            files[where] = _Coco(_coco_bytes(io, where, url, annotations), where)
            chosen[where] = files[where].chosen(names)
        planes.append(files[where].plane(url, chosen[where], ids))
    if ids == "semantic":       # one value must mean one category in every plane
        meanings = {tuple(sorted((i, f.categories[i]) for i in chosen[w])) for w, f in files.items()}
        if len(meanings) != 1:
            raise ValueError(f"the COCO files give the categories different ids: {sorted(meanings)}; with ids: "
                             "semantic a value would mean different things in different planes")

    # the grid: what the COCO entries state, and the header of the first image whose entry states nothing
    counts: dict[Grid, int] = {}
    for _, stated, _ in planes:
        if stated is not None:
            counts[stated] = counts.get(stated, 0) + 1
    if len(counts) > 1:
        raise ValueError("the images of one array need one `height` and `width` in pixels; their `images` entries "
                         f"state {_sizes(counts)}; bind the images of each size as an array of their own")
    measure = {k: url for k, (url, stated, _) in enumerate(planes) if stated is None}
    zips: dict[str, ZipFile] = {}
    grid = next(iter(counts), None)
    if measure:
        first = next(iter(measure))
        got = _image_grid(io, measure.pop(first), zips)
        if grid is not None and got != grid:
            raise ValueError(f"{planes[first][0]}: its COCO entry states no `height` and `width`, and its own "
                             f"header states {got[0]}x{got[1]} (height x width), but the entries that state a "
                             f"size state {_sizes(counts)}; {len(measure) + 1} images have entries without a "
                             "size. Bind the images of each size as an array of their own")
        grid = got
    for url, _, shapes in planes:
        for _, shape in shapes:
            xs, ys = [x for ring in shape for x in ring[0]], [y for ring in shape for y in ring[1]]
            if max(xs) < 0 or min(xs) > grid[1] or max(ys) < 0 or min(ys) > grid[0]:
                raise ValueError(f"{url}: an annotation spans x {min(xs):g}..{max(xs):g}, y {min(ys):g}.."
                                 f"{max(ys):g}, wholly outside the {grid[1]}x{grid[0]} (width x height) image; "
                                 "is this the image the polygons were drawn on?")
    return _Planes(planes, grid, measure, io, zips)
