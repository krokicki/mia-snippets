"""JPEG images and the polygons one MS COCO JSON file holds for them, where the COCO file lists only some of the
images of its folder: the planes are the images the file lists, and no other.

The urls are the COCO file and the images (usually one glob over their folder), the same for a raw and for its
labels. An image file is a plane when an `images` entry of the COCO file has its file name (`file_name`, compared
as written with the last path step of the url); a file without an entry is left out, since the COCO file says
nothing about it, and an entry without a file raises. The planes are in the order of the image urls.

`params.read` says what the array is: 'image' decodes the JPEGs (a colour JPEG's samples as c), 'instance' and
'semantic' fill each annotation's `segmentation` rings `[x0, y0, x1, y1, ...]` on the `height` and `width` the
entry states, with the annotation's number in its image or with its category id.

`open_array` fetches the COCO file and, for the images, the first JPEG (its header only is parsed); it checks
every annotation it will draw. `read` decodes or draws the planes it is asked for.
"""
import json
import math
from collections import Counter
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

READS = ("image", "instance", "semantic")
REPEATED = ("first", "last", "most")
LISTS = ("images", "annotations", "categories")
SHOWN = 5           # names an error quotes before it is cut
ID_MAX = 65535      # the labels are uint16
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


class _Entry(NamedTuple):
    """One element of the COCO file's `images`."""
    file_name: str
    id: int | str
    height: object
    width: object


class _Shape(NamedTuple):
    """One annotation as it is drawn: its value and its rings, each (N, 2) float64 of x, y."""
    value: int
    rings: list[np.ndarray]


def _steps(url: str) -> list[str]:
    """The path steps of a file url as written: of the member for `<zip url>::<member>`, of the url's path
    otherwise. Nothing is percent-decoded: a member named `a%2Fb.jpg` has the one step `a%2Fb.jpg`."""
    _, sep, member = url.rpartition("::")
    return (member if sep else url.partition("://")[2].partition("/")[2]).split("/")


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _ranges(starts: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """starts[0], starts[0] + 1, ... (counts[0] numbers), then the same from every further start."""
    ends = np.cumsum(counts, dtype=np.int64)
    return np.arange(ends[-1] if len(ends) else 0, dtype=np.int64) + np.repeat(starts - (ends - counts), counts)


def _document(io: IO, url: str) -> dict:
    """The COCO file at `url`, parsed whole."""
    try:
        doc = json.loads(io.fetch(url).read_text(encoding="utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a UTF-8 JSON document: {e}") from None
    has = [k for k in LISTS if isinstance(doc, dict) and isinstance(doc.get(k), list)]
    if has != list(LISTS):
        raise ValueError(f"{url}: not a COCO file: it needs the lists `images`, `annotations` and `categories`, "
                         f"and has {has or 'none of them'}")
    return doc


def _entries(doc: dict, where: str) -> list[_Entry]:
    """The `images` entries in file order; an entry that is listed again unchanged is one entry."""
    entries: list[_Entry] = []
    by_id: dict[int | str, _Entry] = {}
    for im in doc["images"]:
        if not (isinstance(im, dict) and isinstance(im.get("file_name"), str) and im["file_name"].split("/")[-1]):
            raise ValueError(f"{where}: an `images` entry has no `file_name`: {str(im)[:120]}")
        if not (_whole(im.get("id")) or isinstance(im.get("id"), str)):
            raise ValueError(f"{where}: an `images` entry has no integer or string `id`: {str(im)[:120]}")
        entry = _Entry(im["file_name"], im["id"], im.get("height"), im.get("width"))
        known = by_id.setdefault(entry.id, entry)
        if known is entry:
            entries.append(entry)
        elif known != entry:
            raise ValueError(f"{where}: `images` gives the id {entry.id!r} to {known.file_name!r} "
                             f"({known.width}x{known.height}) and to {entry.file_name!r} ({entry.width}x"
                             f"{entry.height}), so the file does not say whose the annotations of that image_id "
                             "are")
    if not entries:
        raise ValueError(f"{where}: its `images` list is empty, so it lists no image to read")
    return entries


def _annotations(doc: dict, where: str) -> dict[int | str, list[dict]]:
    """The annotations of each image id, in file order."""
    out: dict[int | str, list[dict]] = {}
    for a in doc["annotations"]:
        if not isinstance(a, dict):
            raise ValueError(f"{where}: an element of `annotations` is not an object: {str(a)[:120]}")
        image = a.get("image_id")
        if _whole(image) or isinstance(image, str):
            out.setdefault(image, []).append(a)
    return out


def _categories(doc: dict, where: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id")) and isinstance(c.get("name"), str)) or c["id"] in out:
            raise ValueError(f"{where}: a category needs an integer `id` of its own and a `name`, got "
                             f"{str(c)[:120]}")
        out[c["id"]] = c["name"]
    return out


def _planes(entries: list[_Entry], images: list[str], where: str) -> list[tuple[str, list[_Entry]]]:
    """The image urls that the COCO file lists, in their own order, each with its entries in file order.

    An entry is the image url whose last path steps are its `file_name` (one step for a bare name; the folders
    too when `file_name` carries them). An entry without a url raises, and so does one with several; a url
    without an entry is not a plane."""
    steps = [_steps(url) for url in images]
    by_base: dict[str, list[int]] = {}
    for k, s in enumerate(steps):
        by_base.setdefault(s[-1], []).append(k)
    found: dict[int, list[_Entry]] = {}
    missing: list[str] = []
    for entry in entries:
        name = entry.file_name.split("/")
        files = [k for k in by_base.get(name[-1], []) if steps[k][-len(name):] == name]
        if len(files) > 1:
            raise ValueError(f"{where} lists {entry.file_name!r}, and {len(files)} of the image urls have that "
                             f"file name: {_cut([images[k] for k in files])}. The COCO file names an image by "
                             "its file name, so give the one folder its images are in")
        if files:
            found.setdefault(files[0], []).append(entry)
        else:
            missing.append(entry.file_name)
    if missing:
        raise ValueError(f"{where} lists {len(entries)} images, and {len(missing)} of them are none of the "
                         f"{len(images)} image files of the urls (compared by file name, as written): "
                         f"{_cut(missing)}. The urls' image files are e.g. "
                         f"{_cut(['/'.join(s[-2:]) for s in steps])}. Is this the folder of this COCO file?")
    return [(images[k], found[k]) for k in sorted(found)]


def _choose(planes: list[tuple[str, list[_Entry]]], annotations: dict[int | str, list[dict]],
            repeated: str | None, needed: bool, where: str) -> list[tuple[str, _Entry]]:
    """One entry per plane. A file name with several entries (the image annotated more than once) takes the one
    `repeated` says; without it the image array takes the first, their sizes being equal, and a label raises."""
    several = [(url, es) for url, es in planes if len(es) > 1]
    for url, es in several:
        if len({(e.height, e.width) for e in es}) > 1:
            raise ValueError(f"{where}: the `images` entries of {es[0].file_name!r} state different sizes "
                             f"(width x height): {_cut([f'{e.width}x{e.height} (id {e.id!r})' for e in es])}; "
                             "one file has one size")
    if several and repeated is None and needed:
        shown = "; ".join(f"{es[0].file_name}: " + ", ".join(
            f"id {e.id!r} with {len(annotations.get(e.id, ()))} annotations" for e in es)
            for _, es in several[:SHOWN])
        raise ValueError(f"{where}: {len(several)} of the {len(planes)} listed images have more than one "
                         f"`images` entry of their file name ({shown}{'; ...' if len(several) > SHOWN else ''}), "
                         "each with annotations of its own. One entry makes a plane: params.repeated 'first' or "
                         "'last' takes the first or last of them in the file, 'most' the one with the most "
                         "annotations (the first of those that have equally many)")

    def one(es: list[_Entry]) -> _Entry:
        if repeated == "most":
            return max(es, key=lambda e: len(annotations.get(e.id, ())))    # max keeps the first of equals
        return es[-1 if repeated == "last" else 0]

    return [(url, one(es)) for url, es in planes]


def _grid(chosen: list[tuple[str, _Entry]], where: str) -> tuple[int, int]:
    sizes = Counter((e.height, e.width) for _, e in chosen)
    size = next(iter(sizes))
    if len(sizes) != 1 or not all(_whole(n) and n > 0 for n in size):
        raise ValueError(f"{where}: the images of one array need one `height` and `width` in pixels; the "
                         f"entries of the listed images state (height, width): number of images = {dict(sizes)}. "
                         "This snippet reads images of one size")
    return size


def _shapes(entry: _Entry, annotations: list[dict], categories: dict[int, str], read: str,
            grid: tuple[int, int], where: str) -> list[_Shape]:
    """The annotations of one image, checked: each one's value and rings."""
    at = f"{where}: {entry.file_name!r}"
    if read == "instance" and len(annotations) > ID_MAX:
        raise ValueError(f"{at} has {len(annotations)} annotations; their numbers do not fit the uint16 array")
    out: list[_Shape] = []
    for number, a in enumerate(annotations, 1):
        this = f"{at}: annotation {a.get('id')!r}"
        category, seg = a.get("category_id"), a.get("segmentation")
        if not _whole(category) or category not in categories:
            raise ValueError(f"{this} has category_id {category!r}, which is none of the file's categories "
                             f"{sorted(categories.items())}")
        if read == "semantic" and not 1 <= category <= ID_MAX:
            raise ValueError(f"{this} has category_id {category}, outside 1..{ID_MAX}: 0 is background and the "
                             "array is uint16")
        if isinstance(seg, dict):
            raise ValueError(f"{this}: the segmentation is a run-length mask (RLE), not polygons; this snippet "
                             "reads polygon segmentations only")
        if not isinstance(seg, list) or not seg:
            raise ValueError(f"{this}: no polygon in `segmentation` ({str(seg)[:80]}); a box-only annotation is "
                             "not a segmentation and this snippet does not fill boxes")
        rings = []
        for ring in seg:
            if not (isinstance(ring, list) and len(ring) >= 6 and len(ring) % 2 == 0 and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in ring)):
                raise ValueError(f"{this}: a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more "
                                 f"points of finite numbers, got {str(ring)[:80]}")
            rings.append(np.array(ring, np.float64).reshape(-1, 2))
        low = np.min([r.min(axis=0) for r in rings], axis=0)
        high = np.max([r.max(axis=0) for r in rings], axis=0)
        if (high < 0).any() or (low > (grid[1], grid[0])).any():
            raise ValueError(f"{this} spans x {low[0]:g}..{high[0]:g}, y {low[1]:g}..{high[1]:g}, wholly outside "
                             f"the {grid[1]}x{grid[0]} image the file states; is this the image the polygons "
                             "were drawn on?")
        out.append(_Shape(number if read == "instance" else category, rings))
    return out


def _filled(rings: list[np.ndarray], grid: tuple[int, int]) -> tuple[int, int, np.ndarray]:
    """The pixels inside an annotation, as (first row, first column, mask of its bounding rows and columns).

    A pixel (y, x) is inside when its centre (x + 0.5, y + 0.5) is inside one of the rings, each closed (its last
    point joined to its first) and filled by the even-odd rule: an odd number of the ring's edges cross the
    pixel's row centre line left of the centre. What lies beyond the grid is cut."""
    ny, nx = grid
    low = np.min([r.min(axis=0) for r in rings], axis=0)
    high = np.max([r.max(axis=0) for r in rings], axis=0)
    # the first pixel whose centre is not below `low`, and the first whose centre is not below `high`
    x0, y0 = (int(v) for v in np.clip(np.ceil(low - 0.5), 0, (nx, ny)))
    x1, y1 = (int(v) for v in np.clip(np.ceil(high - 0.5), 0, (nx, ny)))
    mask = np.zeros((max(y1 - y0, 0), max(x1 - x0, 0)), bool)
    if not mask.size:
        return y0, x0, mask
    centres = np.arange(nx) + 0.5
    for ring in rings:
        x, y = ring[:, 0], ring[:, 1]
        xb, yb = np.roll(x, -1), np.roll(y, -1)             # each point's successor; the last one's is the first
        # an edge crosses the rows whose centre lies in [min(y, yb), max(y, yb))
        row0 = np.clip(np.ceil(np.minimum(y, yb) - 0.5), 0, ny).astype(np.int64)
        row1 = np.clip(np.ceil(np.maximum(y, yb) - 0.5), 0, ny).astype(np.int64)
        rows = row1 - row0
        edge = np.repeat(np.arange(len(x)), rows)           # one (edge, row) pair for every crossing
        row = _ranges(row0, rows)
        cross = x[edge] + (xb[edge] - x[edge]) * (row + 0.5 - y[edge]) / (yb[edge] - y[edge])
        left = np.searchsorted(centres, cross)              # the pixel centres of the row left of the crossing
        # every pixel from `left` on has the crossing on its left: count them along the row, odd is inside
        turns = np.zeros((mask.shape[0], mask.shape[1] + 1), np.int64)
        np.add.at(turns, (row - y0, np.clip(left, x0, x1) - x0), 1)
        mask |= (np.cumsum(turns[:, :-1], axis=1) & 1).astype(bool)
    return y0, x0, mask


def _paint(shapes: list[_Shape], grid: tuple[int, int]) -> np.ndarray:
    """The annotations painted with their values on a (Y, X) grid, 0 elsewhere. Where annotations overlap, the
    one covering fewer pixels is on top, of equals the later in the file."""
    out = np.zeros(grid, np.uint16)
    filled = [_filled(shape.rings, grid) for shape in shapes]
    for k in sorted(range(len(shapes)), key=lambda k: -int(filled[k][2].sum())):    # stable: file order of equals
        y0, x0, mask = filled[k]
        out[y0:y0 + mask.shape[0], x0:x0 + mask.shape[1]][mask] = shapes[k].value
    return out


def _jpeg_header(data: bytes, name: str) -> tuple[int, int, int]:
    """(height, width, samples) from the start-of-frame segment of an 8-bit JPEG; nothing is decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r})")
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: not a JPEG marker at byte {pos}, before any start-of-frame segment")
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF and pos + 10 <= len(data):
            if data[pos + 4] != 8:
                raise ValueError(f"{name}: a {data[pos + 4]}-bit JPEG; this snippet reads 8-bit JPEGs only")
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9])
        elif marker in (0xDA, 0xD9):                    # start of scan, end of image: no frame header came before
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    raise ValueError(f"{name}: a JPEG without a start-of-frame segment in its {len(data)} bytes")


class _Stack:
    """One listed image per z plane; no z axis when there is one image."""
    access = "plane"            # any y/x region of a plane costs the decoding or the drawing of the whole plane
    voxel_size_nm = None        # a COCO file states no pixel size, and a JPEG's density is a print size

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, count: int, plane_axes: str, plane_shape: tuple[int, ...], dtype: str) -> None:
        self._count = count
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        self.axes = ("z" if count > 1 else "") + plane_axes
        self.shape = ((count,) if count > 1 else ()) + plane_shape
        self.dtype = np.dtype(dtype)

    def _make(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._make(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes.lstrip("z"))    # ([c,] y, x) of one plane
        if "z" not in self.axes:
            return self._plane(0)[inner].copy()
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self._count)[z])[inner].copy()     # IndexError when out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(self._count)[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], bool)[inner].shape), self.dtype)
        return np.stack(planes)


class _Pixels(_Stack):
    """The JPEGs: (Y, X) per plane for grey files, (3, Y, X) for colour ones (c = R, G, B)."""

    def __init__(self, io: IO, urls: list[str], grid: tuple[int, int], where: str) -> None:
        self._io, self._urls, self._grid, self._where = io, urls, grid, where
        self._samples = self._check(0, _jpeg_header(self._bytes(0), urls[0]))
        colour = self._samples == 3
        super().__init__(len(urls), "cyx" if colour else "yx", ((3,) if colour else ()) + grid, "uint8")

    def _bytes(self, k: int) -> bytes:
        return self._io.fetch(self._urls[k]).read_bytes()   # a zip member comes inflated and CRC-checked

    def _check(self, k: int, found: tuple[int, int, int]) -> int:
        """The sample count of file k, whose height and width must be what the COCO file says."""
        ny, nx, samples = found
        if samples not in (1, 3):
            raise ValueError(f"{self._urls[k]}: a JPEG of {samples} samples; this snippet reads grey and "
                             "three-sample (RGB) JPEGs only")
        if (ny, nx) != self._grid:
            raise ValueError(f"{self._urls[k]}: the JPEG is {nx}x{ny} (width x height) but its `images` entry in "
                             f"{self._where} says {self._grid[1]}x{self._grid[0]}; the polygons are drawn on the "
                             "grid of that entry, so the two must agree")
        return samples

    def _make(self, k: int) -> np.ndarray:
        url, data = self._urls[k], self._bytes(k)
        if data[:3] != b"\xff\xd8\xff":
            raise ValueError(f"{url} is not a JPEG (starts {data[:4]!r})")
        img = np.asarray(imagecodecs.jpeg_decode(data))
        if img.dtype != self.dtype or img.ndim not in (2, 3):
            raise ValueError(f"{url}: decoded as {img.dtype} {img.shape}; this snippet reads 8-bit grey (Y, X) "
                             "and colour (Y, X, 3) JPEGs only")
        samples = self._check(k, (img.shape[0], img.shape[1], 1 if img.ndim == 2 else img.shape[2]))
        if samples != self._samples:
            kinds = {1: "grey", 3: "colour"}
            raise ValueError(f"{url}: a {kinds[samples]} JPEG, but the array's first file is "
                             f"{kinds[self._samples]}; all files of one array must agree")
        return img if samples == 1 else np.moveaxis(img, 2, 0)


class _Painted(_Stack):
    """The polygons of each listed image: uint16, 0 where no annotation is."""

    def __init__(self, shapes: list[list[_Shape]], grid: tuple[int, int]) -> None:
        self._shapes, self._grid = shapes, grid
        super().__init__(len(shapes), "yx", grid, "uint16")

    def _make(self, k: int) -> np.ndarray:
        return _paint(self._shapes[k], self._grid)


def open_array(src: Source, io: IO) -> Array:
    read, repeated = src.params.get("read"), src.params.get("repeated")
    if read not in READS:
        raise ValueError(f"params.read must be one of {READS}: 'image' for the JPEGs the COCO file lists, "
                         "'instance' or 'semantic' for their polygons (each annotation's number in its image, or "
                         f"its category id); got {read!r}")
    if repeated is not None and repeated not in REPEATED:
        raise ValueError(f"params.repeated must be one of {REPEATED}, got {repeated!r}")
    urls = [u for url in src.urls for u in io.expand(url)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    cocos = [u for u in urls if _steps(u)[-1].lower().endswith(".json")]
    images = [u for u in urls if not _steps(u)[-1].lower().endswith(".json")]
    kinds = dict(Counter("." + _steps(u)[-1].rpartition(".")[2].lower() for u in urls))
    if len(cocos) != 1 or not images:
        raise ValueError("the urls are one COCO file (a url whose name ends in .json) and the images it lists "
                         "(usually one glob over their folder, e.g. '<zip url>::<folder>/*.jpg'); after glob "
                         f"expansion they name {len(cocos)} .json files and {len(images)} other files (by "
                         f"extension: {kinds})" + (f": {_cut(cocos)}. Bind each COCO file with its image folder "
                                                   "as an array of its own" if len(cocos) > 1 else ""))
    where = cocos[0]
    doc = _document(io, where)
    annotations = _annotations(doc, where)
    planes = _planes(_entries(doc, where), images, where)
    chosen = _choose(planes, annotations, repeated, read != "image", where)
    grid = _grid(chosen, where)
    if read == "image":
        return _Pixels(io, [url for url, _ in chosen], grid, where)
    categories = _categories(doc, where)
    return _Painted([_shapes(e, annotations.get(e.id, []), categories, read, grid, where) for _, e in chosen], grid)
