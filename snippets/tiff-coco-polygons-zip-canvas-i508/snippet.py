"""Multi-channel grey TIFF files of differing height and width, members of one zip, each with a COCO JSON of its
own beside it (`<stem>.tif` and `<stem>.json` in one folder): one image per z plane with its pages as channels
(zcyx), or the polygons of its JSON painted on the same plane (zyx).

An array has one shape, so every plane is a canvas (`params.canvas`, or the files' own size where they all have
one). A file sits unchanged at the top left of its plane: file pixel (y, x) is plane pixel (y, x), so a polygon's
coordinates are plane coordinates, and the rest of the plane is 0. Nothing is cropped or resampled.

The planes are the TIFFs `params.images` matches that have a JSON beside them, sorted by name; a TIFF without one
is not in the array, since nothing says that it shows no object. The images and their labels are bound with the
same url and the same `images`, `exclude`, `channels`, `canvas`, `skip_larger` and `skip_fitting`, so both hold
the same file in the same plane at the same place.

`open_array` reads the zip's directory, every paired JSON and the first image file directory (IFD) of every
paired TIFF, so heights, widths, channel counts, dtypes and pixel sizes are known before any pixel is read, and a
JSON whose `width` and `height` are not its TIFF's raises there. `read` inflates and decodes the files of the
planes it is asked for, and none for a region that lies on the fill.
"""
import json
import math
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import NamedTuple
from zipfile import BadZipFile, ZipFile, ZipInfo

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LABELS = ("instance", "semantic")
SHOWN = 30                  # names, sizes or folders an error lists before it is cut
ID_MAX = 65535              # the labels are uint16
HEAD = 4096                 # bytes of a TIFF inflated for its first IFD; one that has it later is read whole
BLOCK = 1 << 20             # io reads a remote file in blocks of this size
PIECE = 8 << 20             # ... and fetches a whole file in pieces of this size
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
# TIFF tags read from the first IFD
WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, XRES, YRES, FORMAT = 256, 257, 258, 270, 277, 282, 283, 339
FIELD = {1: "B", 2: "s", 3: "H", 4: "I", 5: "II"}       # BYTE, ASCII, SHORT, LONG, RATIONAL
KIND = {1: "uint", 2: "int", 3: "float"}                # SampleFormat
DTYPES = ("uint8", "uint16", "uint32", "int8", "int16", "int32", "float32", "float64")
UNIT_NM = {"nm": 1.0, "micron": 1e3, "um": 1e3, "µm": 1e3, "\\u00B5m": 1e3, "\\u00b5m": 1e3, "mm": 1e6, "cm": 1e7}


class _Layout(NamedTuple):
    """What a TIFF holds, as tifffile names it."""
    axes: str                               # "YX", "CYX"; "ZCYX", "TCYX", ... for a stack
    shape: tuple[int, ...]
    dtype: str
    pixel: tuple[float, float] | None       # nm per pixel along (y, x), where the file states it in a known unit


class _Polygons(NamedTuple):
    """The polygons of one image: `xy` holds the points of all rings one after another, ring r has `size[r]` of
    them and belongs to annotation `ann[r]` (numbered from 0 in file order), which is painted `values[ann[r]]`."""
    values: np.ndarray      # (A,) uint16
    ann: np.ndarray         # (R,) int64
    size: np.ndarray        # (R,) int64
    xy: np.ndarray          # (N, 2) float64: x, y


class _File(NamedTuple):
    """One plane: a TIFF member, its JSON member and what the two say."""
    tif: ZipInfo
    doc: ZipInfo
    name: str               # <zip url>::<TIFF member>, for errors
    layout: _Layout

    @property
    def channels(self) -> int:
        return self.layout.shape[0] if self.layout.axes == "CYX" else 1

    @property
    def size(self) -> tuple[int, int]:
        return self.layout.shape[-2:]


def _cut(items: list[str]) -> str:
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items) - SHOWN} more)" if len(items) > SHOWN else "")


def _offers(names: list[str]) -> str:
    """What the zip holds, as patterns a binding can use: one per folder and extension, with its file count."""
    count: Counter[str] = Counter()
    for name in names:
        folder, slash, base = name.rpartition("/")
        ext = base.rpartition(".")[2] if "." in base[1:] else ""
        count[f"{folder}{slash}*" + (f".{ext}" if ext else "")] += 1
    return _cut([f"'{pattern}' ({n})" for pattern, n in sorted(count.items())])


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hw(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) and v > 0 for v in value)


def _ranges(starts: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """starts[0], starts[0] + 1, ... (counts[0] numbers), then the same from every further start."""
    ends = np.cumsum(counts, dtype=np.int64)
    return np.arange(ends[-1] if len(ends) else 0, dtype=np.int64) + np.repeat(starts - (ends - counts), counts)


# -- the TIFFs

def _pixel(xres: object, yres: object, unit: object) -> tuple[float, float] | None:
    """nm per pixel along (y, x) from the resolution tags (pixels per unit, as (numerator, denominator)) and the
    unit an ImageJ description names; None where one of them is missing, zero or a unit not listed above."""
    scale = UNIT_NM.get(unit) if isinstance(unit, str) else None
    if scale is None:
        return None
    out = []
    for res in (yres, xres):
        if not (isinstance(res, tuple) and len(res) == 2 and res[0] > 0 and res[1] > 0):
            return None
        out.append(scale * res[1] / res[0])
    return out[0], out[1]


def _imagej(description: str) -> dict[str, str]:
    """The key=value lines of an ImageJ image description; empty for any other description."""
    lines = description.split("\n")
    if not lines[0].startswith("ImageJ="):
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line)


def _from_head(head: bytes) -> _Layout | None:
    """A file's layout from its first IFD alone, for a classic TIFF that ImageJ wrote: its description states the
    numbers of channels, slices and frames, and every page has the first one's size. None for any other file
    (BigTIFF, no ImageJ description, an IFD or a value beyond `head`), which is then read whole."""
    order = {b"II*\x00": "<", b"MM\x00*": ">"}.get(head[:4])
    if order is None or len(head) < 8:
        return None
    at = struct.unpack(order + "I", head[4:8])[0]
    if at + 2 > len(head):
        return None
    entries = struct.unpack(order + "H", head[at:at + 2])[0]
    if at + 2 + 12 * entries > len(head):
        return None
    tags: dict[int, tuple] = {}
    for k in range(entries):
        entry = head[at + 2 + 12 * k:at + 14 + 12 * k]
        tag, kind, n = struct.unpack(order + "HHI", entry[:8])
        if tag not in (WIDTH, HEIGHT, BITS, DESCRIPTION, SAMPLES, XRES, YRES, FORMAT):
            continue
        if kind not in FIELD:
            return None
        form = f"{order}{n}s" if kind == 2 else f"{order}{n * len(FIELD[kind])}{FIELD[kind][0]}"
        size = struct.calcsize(form)
        start = at + 10 + 12 * k if size <= 4 else struct.unpack(order + "I", entry[8:])[0]   # inline, or an offset
        if start + size > len(head):
            return None
        tags[tag] = struct.unpack(form, head[start:start + size])
    if not {WIDTH, HEIGHT, DESCRIPTION} <= set(tags) or tags.get(SAMPLES, (1,))[0] != 1:
        return None
    try:
        stated = _imagej(tags[DESCRIPTION][0].rstrip(b"\x00").decode("utf-8"))
        images = int(stated.get("images", 1))
        counts = [int(stated.get(key, 1)) for key in ("frames", "slices", "channels")]
    except ValueError:
        return None
    if not stated or min(counts) < 1 or math.prod(counts) != images:
        return None
    dtype = f"{KIND.get(tags.get(FORMAT, (1,))[0])}{tags.get(BITS, (1,))[0]}"
    if dtype not in DTYPES:
        return None
    axes = "".join(letter for letter, n in zip("TZC", counts) if n > 1) + "YX"
    shape = (*(n for n in counts if n > 1), tags[HEIGHT][0], tags[WIDTH][0])
    return _Layout(axes, shape, dtype, _pixel(tags.get(XRES), tags.get(YRES), stated.get("unit")))


def _from_file(data: bytes, name: str) -> tuple[_Layout, tifffile.TiffFile]:
    """A whole file's layout as tifffile reads it, and the opened file."""
    if data[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        raise ValueError(f"{name} is not a TIFF file (starts {data[:8]!r}); params.images must match the TIFF "
                         "files and nothing else (macOS sidecars such as __MACOSX/._x.tif are no TIFFs)")
    try:
        tif = tifffile.TiffFile(BytesIO(data))
        s, tags = tif.series[0], tif.pages[0].tags
        res = [tags[key].value if key in tags else None for key in ("XResolution", "YResolution")]
        layout = _Layout(s.axes, tuple(s.shape), np.dtype(s.dtype).newbyteorder("=").name,
                         _pixel(res[0], res[1], (tif.imagej_metadata or {}).get("unit")))
        series = len(tif.series)
    except Exception as e:      # tifffile raises its own errors, struct.error and others on a damaged file
        raise ValueError(f"{name}: tifffile cannot read it: {type(e).__name__}: {e}") from None
    if series != 1:
        raise ValueError(f"{name}: tifffile reads {series} series; this snippet reads files of one series")
    return layout, tif


# -- the COCO files

def _document(z: ZipFile, f: _File) -> tuple[dict, dict, str]:
    """A file's COCO JSON, parsed and checked against its TIFF: the document, its one images[] entry, and the
    JSON's name for errors."""
    where = f"{f.name.rpartition('::')[0]}::{f.doc.filename}"
    try:
        doc = json.loads(z.read(f.doc).decode("utf-8-sig"))     # zipfile inflates it and checks its CRC
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{where}: not a UTF-8 JSON document: {e}") from None
    images = doc.get("images") if isinstance(doc, dict) else None
    if not isinstance(images, list) or not isinstance(doc.get("annotations"), list) \
            or not isinstance(doc.get("categories"), list):
        raise ValueError(f"{where}: not a COCO JSON (an object with the lists `images`, `annotations` and "
                         f"`categories`; it has {sorted(doc) if isinstance(doc, dict) else type(doc).__name__}). "
                         f"Its TIFF {f.tif.filename} can be left out with params.exclude")
    if len(images) != 1 or not isinstance(images[0], dict):
        raise ValueError(f"{where}: images[] has {len(images)} entries; this snippet reads a COCO file that is "
                         "one image's own, found beside the TIFF by its name, and takes all its annotations for "
                         "that TIFF")
    entry = images[0]
    h, w = f.size
    if (entry.get("height"), entry.get("width")) != (h, w):
        raise ValueError(f"{where}: images[0] states height {entry.get('height')!r} and width "
                         f"{entry.get('width')!r}, but {f.tif.filename} is {h}x{w} (height x width); the polygons "
                         "are placed in the TIFF's pixels, so the two must agree")
    return doc, entry, where


def _categories(doc: dict, where: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for c in doc["categories"]:
        if not (isinstance(c, dict) and _whole(c.get("id")) and isinstance(c.get("name"), str)) or c["id"] in out:
            raise ValueError(f"{where}: a category needs a whole-number `id` of its own and a `name`, got "
                             f"{str(c)[:120]}")
        out[c["id"]] = c["name"]
    return out


def _polygons(doc: dict, entry: dict, size: tuple[int, int], names: list[str] | None, mode: str, where: str,
              seen: Counter) -> _Polygons:
    """The polygons of the annotations of the chosen categories, checked. `seen` counts every annotation of the
    file by its category name, chosen or not."""
    categories = _categories(doc, where)
    chosen = set(categories)
    if names is not None:
        chosen = set()
        for name in names:
            found = [i for i, n in categories.items() if n == name]
            if len(found) != 1:
                raise ValueError(f"{where}: params.categories names {name!r}, which is the name of {len(found)} "
                                 f"of its categories; the file has {sorted(categories.items())}")
            chosen.add(found[0])
    values, ann, sizes, numbers = [], [], [], []
    for a in doc["annotations"]:
        at = f"{where}: annotation {a.get('id')!r}" if isinstance(a, dict) else f"{where}: an annotation"
        if not isinstance(a, dict) or a.get("image_id") != entry.get("id"):
            raise ValueError(f"{at} is not of the file's one image (image_id {entry.get('id')!r}): {str(a)[:120]}")
        category = a.get("category_id")
        if not _whole(category) or category not in categories:
            raise ValueError(f"{at} has category_id {category!r}, which is none of the file's categories "
                             f"{sorted(categories.items())}")
        seen[categories[category]] += 1
        if category not in chosen:
            continue
        seg = a.get("segmentation")
        if isinstance(seg, dict) or a.get("iscrowd") not in (None, 0):
            raise ValueError(f"{at}: a run-length mask (iscrowd {a.get('iscrowd')!r}); this snippet reads polygon "
                             "segmentations only")
        if not isinstance(seg, list) or not seg:
            raise ValueError(f"{at}: no polygon in `segmentation` ({str(seg)[:80]}); a box alone is not drawn")
        value = len(values) + 1 if mode == "instance" else category
        if not 1 <= value <= ID_MAX:
            raise ValueError(f"{at} needs the value {value} ("
                             f"{'its number among the annotations' if mode == 'instance' else 'its category_id'}"
                             f"), outside 1..{ID_MAX}: 0 is background and the array is uint16")
        points = []
        for ring in seg:
            if not (isinstance(ring, list) and len(ring) >= 6 and len(ring) % 2 == 0 and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in ring)):
                raise ValueError(f"{at}: a segmentation ring must be [x0, y0, x1, y1, ...] with 3 or more points "
                                 f"of finite numbers, got {str(ring)[:80]}")
            ann.append(len(values))
            sizes.append(len(ring) // 2)
            points += ring
        xy = np.array(points, np.float64).reshape(-1, 2)
        low, high = xy.min(axis=0), xy.max(axis=0)
        if (high < 0).any() or low[0] > size[1] or low[1] > size[0]:
            raise ValueError(f"{at} spans x {low[0]:g}..{high[0]:g}, y {low[1]:g}..{high[1]:g}, wholly outside the "
                             f"{size[1]}x{size[0]} (width x height) image; is this the image the polygons were "
                             "drawn on?")
        values.append(value)
        numbers.append(xy)
    return _Polygons(np.array(values, np.uint16), np.array(ann, np.int64), np.array(sizes, np.int64),
                     np.concatenate(numbers) if numbers else np.zeros((0, 2), np.float64))


def _paint(plane: _Polygons, grid: tuple[int, int]) -> np.ndarray:
    """The annotations painted with their values on a (Y, X) grid, 0 elsewhere. A pixel is inside an annotation
    when its centre (x + 0.5, y + 0.5) is inside one of the annotation's rings, each closed and filled by the
    even-odd rule. Where annotations overlap, the one covering fewer pixels is on top, of equals the later in the
    file."""
    ny, nx = grid
    out = np.zeros(grid, np.uint16)
    if not len(plane.xy):
        return out
    x, y = plane.xy[:, 0], plane.xy[:, 1]
    ends = np.cumsum(plane.size)
    after = np.arange(1, len(x) + 1)
    after[ends - 1] = ends - plane.size                 # each point's successor: a ring's last point closes it
    xb, yb = x[after], y[after]
    # an edge spans the rows whose centre lies in [min(ya, yb), max(ya, yb)); those outside the grid are left out
    row0 = np.clip(np.ceil(np.minimum(y, yb) - 0.5), 0, ny).astype(np.int64)
    row1 = np.clip(np.ceil(np.maximum(y, yb) - 0.5), 0, ny).astype(np.int64)
    rows = np.maximum(row1 - row0, 0)
    edge = np.repeat(np.arange(len(x)), rows)           # one (edge, row) pair for every such crossing
    row = _ranges(row0, rows)
    cross = x[edge] + (xb[edge] - x[edge]) * (row + 0.5 - y[edge]) / (yb[edge] - y[edge])
    left = np.searchsorted(np.arange(nx) + 0.5, cross)  # the pixel centres of the row left of the crossing
    ring = np.repeat(np.arange(len(plane.size)), plane.size)[edge]
    # a closed ring crosses a row's centre line an even number of times: in the order of `left`, the first and
    # second crossing, the third and fourth, ... bound the runs of pixels inside the ring
    key = np.sort((ring * ny + row) * (nx + 1) + left)
    start, run = key[0::2], key[1::2] - key[0::2]
    line = start // (nx + 1)                            # ring * ny + row
    pixel = _ranges(line % ny * nx + start % (nx + 1), run)
    inside = np.unique(np.repeat(plane.ann[line // ny], run) * (ny * nx) + pixel)   # (annotation, pixel), once
    if not len(inside):
        return out
    ann, pixel = inside // (ny * nx), inside % (ny * nx)
    order = np.argsort(-np.bincount(ann, minlength=len(plane.values)), kind="stable")    # as they are painted
    rank = np.empty(len(order), np.int64)
    rank[order] = np.arange(len(order))
    top = np.sort(pixel * len(order) + rank[ann])       # per pixel, the annotation painted last comes last
    top = top[np.append(top[1:] // len(order) != top[:-1] // len(order), True)]
    out.reshape(-1)[top // len(order)] = plane.values[order[top % len(order)]]
    return out


# -- the arrays

class _Planes:
    """One file per z plane, at the top left of a canvas of zeros. A file is decoded (a JSON painted) when a
    region that meets it is read; the last one is kept, so the channels and patches of one file cost one
    decoding."""
    access = "plane"            # a deflated member: any region that meets the file costs inflating it whole

    axes: str
    shape: tuple[int, ...]
    dtype: np.dtype

    def __init__(self, files: list[_File]) -> None:
        self._files = files
        self._last: tuple[int, np.ndarray] | None = None
        pixels = {f.layout.pixel for f in files}        # one pixel size for the array, or none
        pixel = pixels.pop() if len(pixels) == 1 else None
        self.voxel_size_nm = None if pixel is None else {"y": pixel[0], "x": pixel[1]}

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, *inner, rows, cols = (np.atleast_1d(v) for v in index)
        out = np.zeros(tuple(len(v) for v in (planes, *inner, rows, cols)), self.dtype)
        for i, k in enumerate(planes.tolist()):
            h, w = self._files[k].size
            on_y, on_x = rows < h, cols < w
            if out[i].size and on_y.any() and on_x.any():       # a region on the fill reads no file
                if self._last is None or self._last[0] != k:
                    self._last = (k, self._build(k))
                out[i][..., np.flatnonzero(on_y)[:, None], np.flatnonzero(on_x)] = \
                    self._last[1][np.ix_(*inner, rows[on_y], cols[on_x])]
        return out[tuple(0 if np.ndim(v) == 0 else slice(None) for v in index)]


class _Pixels(_Planes):
    """The TIFFs: (channels, h, w) per file, stored values as they are."""

    def __init__(self, z: ZipFile, files: list[_File], canvas: tuple[int, int]) -> None:
        super().__init__(files)
        self._zip = z
        self.axes = "zcyx"
        self.shape = (len(files), files[0].channels, *canvas)
        self.dtype = np.dtype(files[0].layout.dtype)

    def _build(self, k: int) -> np.ndarray:
        f = self._files[k]
        found, tif = _from_file(self._zip.read(f.tif), f.name)      # zipfile inflates it and checks its CRC
        with tif:
            if found[:3] != f.layout[:3]:
                raise ValueError(f"{f.name}: read as {found.axes} {found.shape} {found.dtype}, but its first IFD "
                                 f"stated {f.layout.axes} {f.layout.shape} {f.layout.dtype} at open")
            a = np.asarray(tif.series[0].asarray())
        return a.reshape(f.channels, *f.size).astype(self.dtype, copy=False)    # the same values, native order


class _Painted(_Planes):
    """The polygons of each file's JSON painted on its plane: uint16, 0 where none is and beyond the image."""

    def __init__(self, files: list[_File], polygons: list[_Polygons], canvas: tuple[int, int]) -> None:
        super().__init__(files)
        self._polygons = polygons
        self.axes = "zyx"
        self.shape = (len(files), *canvas)
        self.dtype = np.dtype("uint16")

    def _build(self, k: int) -> np.ndarray:
        return _paint(self._polygons[k], self._files[k].size)


# -- open

def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range)."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the url names the zip that holds the TIFFs and their COCO "
                         "JSON files, and the members go in params.images") from None


def _pairs(infos: dict[str, ZipInfo], pattern: object, exclude: object, url: str) -> list[tuple[ZipInfo, ZipInfo]]:
    """The members `pattern` matches and no `exclude` pattern does that have a JSON of their stem beside them,
    each with that JSON, sorted by name."""
    names = list(infos)
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.images is required: an fnmatch pattern over the zip's member names for the "
                         f"TIFFs, e.g. 'folder/*.tif'. {url} holds: {_offers(names)}")
    if exclude is None:
        exclude = []
    if not isinstance(exclude, list) or not all(isinstance(e, str) and e for e in exclude):
        raise ValueError("params.exclude must be a list of fnmatch patterns over the zip's member names (members "
                         f"that params.images matches and this array leaves out), got {exclude!r}")
    matched = sorted(n for n in names if fnmatchcase(n, pattern))
    if not matched:
        raise ValueError(f"params.images {pattern!r} matches no member of {url}, which holds: {_offers(names)}")
    idle = [e for e in exclude if not any(fnmatchcase(n, e) for n in matched)]
    if idle:
        raise ValueError(f"params.exclude {idle} match none of the {len(matched)} members that params.images "
                         f"{pattern!r} matches (a member's whole name is matched, folders included), e.g. "
                         f"{_cut(matched[:3])}")
    kept = [n for n in matched if not any(fnmatchcase(n, e) for e in exclude)]
    wrong = [n for n in kept if n.lower().endswith(".json") or "." not in n.rpartition("/")[2]]
    if wrong:
        raise ValueError(f"params.images {pattern!r} matches {len(wrong)} members that are no TIFFs, e.g. "
                         f"{_cut(wrong[:3])}; it names the TIFFs (their JSON files are found by name). {url} "
                         f"holds: {_offers(names)}")
    beside = {n: n.rpartition(".")[0] + ".json" for n in kept}
    pairs = [(infos[n], infos[beside[n]]) for n in kept if beside[n] in infos]
    if not pairs:
        raise ValueError(f"none of the {len(kept)} members that params.images {pattern!r} and params.exclude "
                         f"choose has a COCO JSON of its name beside it (<stem>.json for <stem>.tif), e.g. "
                         f"{_cut(kept[:3])}; {url} holds: {_offers(names)}")
    return pairs


def _sizes(files: list[_File]) -> str:
    """What the files offer a canvas: their heights and widths with the number of files of each and the pixel
    sizes those state, and the smallest canvas that holds them all."""
    count = Counter(f.size for f in files)
    shown = []
    for (h, w), n in sorted(count.items()):
        pixels = sorted({f.layout.pixel for f in files if f.size == (h, w)}, key=lambda p: p or (0, 0))
        stated = ", ".join("no pixel size" if p is None else f"{p[1]:.4g} nm/px" for p in pixels[:3]) \
            + (f", ... {len(pixels)} values up to {pixels[-1][1]:.4g} nm/px" if len(pixels) > 3 else "")
        shown.append(f"{h}x{w}: {n} ({stated})")
    return (f"the {len(files)} files have these heights and widths (height x width: number of files, and the "
            f"pixel sizes they state): {_cut(shown)}; the smallest canvas that holds them all is canvas: "
            f"[{max(h for h, _ in count)}, {max(w for _, w in count)}]")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    mode, names, channels, canvas = p.get("labels"), p.get("categories"), p.get("channels"), p.get("canvas")
    skip_larger, skip_fitting = p.get("skip_larger", False), p.get("skip_fitting")
    if len(src.urls) != 1 or "::" in src.urls[0].partition("://")[2]:
        raise ValueError("the binding gives one url, the zip that holds the TIFFs and their COCO JSON files (got "
                         f"{list(src.urls)}); the members go in params.images")
    if mode is not None and mode not in LABELS:
        raise ValueError(f"params.labels must be one of {LABELS} (the array is then the polygons; leave it out "
                         f"for the images), got {mode!r}")
    if names is not None and (mode is None or not (isinstance(names, list) and names and len(set(names)) == len(
            names) and all(isinstance(n, str) and n for n in names))):
        raise ValueError("params.categories is a list of distinct COCO category names for an array of polygons "
                         f"(one with params.labels), got {names!r} with labels {mode!r}")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _hw(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if channels is not None and (not _whole(channels) or channels < 1):
        raise ValueError(f"params.channels must be a positive whole number, got {channels!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")

    url = src.urls[0]
    z = _open_zip(url, io)
    infos = {i.filename: i for i in z.infolist() if not i.is_dir()}     # a name listed twice: its last entry
    pairs = _pairs(infos, p.get("images"), p.get("exclude"), url)
    # open reads every JSON and the start of every TIFF, each read a request for one block of the zip. Where the
    # whole zip takes no more requests than that (it comes in pieces of 8 MiB), it is taken whole: a host that
    # limits requests (Zenodo) answers a few long ones sooner than many short ones
    spans = [(i.header_offset, i.header_offset + 30 + len(i.filename.encode()) + SLACK + min(i.compress_size, cap))
             for tif, doc in pairs for i, cap in ((tif, 2 * HEAD), (doc, doc.compress_size))]
    blocks = {b for start, end in spans for b in range(start // BLOCK, (end - 1) // BLOCK + 1)}
    if len(blocks) * PIECE >= z.fp.seek(0, 2):
        z = ZipFile(io.fetch(url))

    files: list[_File] = []
    for tif, doc in pairs:
        name = f"{url}::{tif.filename}"
        with z.open(tif) as member:         # zipfile reads the local header and inflates a deflated member
            layout = _from_head(member.read(HEAD))
        if layout is None:
            layout, opened = _from_file(z.read(tif), name)
            opened.close()
        files.append(_File(tif, doc, name, layout))

    stacks = [f for f in files if f.layout.axes not in ("YX", "CYX")]
    if stacks:
        raise ValueError(f"{len(stacks)} of the {len(files)} TIFFs with a JSON are not one plane of channels "
                         "(tifffile axes YX or CYX): "
                         + _cut([f"{f.tif.filename} ({f.layout.axes} {list(f.layout.shape)})" for f in stacks])
                         + ". A COCO file states one width and height and not which z slice or time point its "
                         "polygons were drawn on, so this snippet places no polygons on a stack; leave these "
                         "files out with params.exclude")
    have = Counter(f.channels for f in files)
    first = {c: next(f.tif.filename for f in files if f.channels == c) for c in have}
    offered = ", ".join(f"{c} channels: {n} file{'s' * (n != 1)} (e.g. {first[c]})" for c, n in sorted(have.items()))
    if channels is not None and channels not in have:
        raise ValueError(f"params.channels is {channels}, but the TIFFs with a JSON have {offered}")
    if channels is None and len(have) > 1:
        raise ValueError("the files of one array must have one number of channels (pages), but the TIFFs with a "
                         f"JSON have {offered}; give params.channels, the number of channels of the files this "
                         "array holds (the others are left out)")
    if channels is not None:
        files = [f for f in files if f.channels == channels]
    dtypes = Counter(f.layout.dtype for f in files)
    if len(dtypes) > 1:
        raise ValueError(f"the files of one array must have one dtype, but they have {dict(dtypes)} (e.g. "
                         + ", ".join(next(f.tif.filename for f in files if f.layout.dtype == d) for d in dtypes)
                         + "); leave files out with params.exclude")

    left = ""               # what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [f for f in files if f.size[0] > skip_fitting[0] or f.size[1] > skip_fitting[1]]
        left = (f"; {len(files) - len(rest)} more files fit params.skip_fitting {skip_fitting[0]}x"
                f"{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no file is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(files)}")
        files = rest
    if canvas is None:
        if len({f.size for f in files}) > 1:
            raise ValueError("params.canvas is required, [height, width] of every plane, since the files differ "
                             f"in size: {_sizes(files)}{left}. Each file is placed at the top left of its plane "
                             "and the rest is 0. Files larger than the canvas raise, or are left out with "
                             "skip_larger: true; files that fit [h, w] are left out with skip_fitting: [h, w], "
                             "which binds the set as arrays by size")
        canvas = list(files[0].size)
    H, W = canvas
    larger = [f for f in files if f.size[0] > H or f.size[1] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the files are larger than params.canvas {H}x{W}, e.g. {larger[0].name} "
                         f"({larger[0].size[0]}x{larger[0].size[1]}); {_sizes(files)}{left}. Nothing is cropped: "
                         "give a canvas that holds them, or skip_larger: true to leave them out of the array")
    if not larger and skip_larger:
        raise ValueError(f"params.skip_larger is true, but no file is larger than params.canvas {H}x{W}; "
                         f"{_sizes(files)}{left}; drop it")
    files = [f for f in files if f.size[0] <= H and f.size[1] <= W]
    if not files:
        raise ValueError(f"no file is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(larger)}{left}")

    documents = [_document(z, f) for f in files]        # every plane's JSON is checked against its TIFF
    if mode is None:
        return _Pixels(z, files, (H, W))
    seen: Counter = Counter()
    polygons = [_polygons(doc, entry, f.size, names, mode, where, seen)
                for f, (doc, entry, where) in zip(files, documents)]
    if not any(len(plane.values) for plane in polygons):
        raise ValueError(f"the {len(files)} JSON files of this array hold no annotation of "
                         f"{'any category' if names is None else f'params.categories {names}'}; their annotations "
                         f"by category: {dict(sorted(seen.items())) or 'none'}")
    if mode == "semantic":      # one value must mean one category in every plane
        meanings = Counter(tuple(sorted(_categories(doc, where).items())) for doc, _, where in documents)
        if len(meanings) > 1:
            raise ValueError("the JSON files give their categories different ids, so with labels: semantic a "
                             f"value would mean different things in different planes: {dict(meanings)}")
    return _Painted(files, polygons, (H, W))
