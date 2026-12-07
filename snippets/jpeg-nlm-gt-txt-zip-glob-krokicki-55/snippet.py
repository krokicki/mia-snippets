"""A label only: the NLM malaria ground-truth text files of the JPEG images of a zip, drawn on the images' grid.

Each url names one zip; `params.glob` picks the images inside it, one per z plane, sorted by member name (the
planes of `jpeg-zip-glob` with the same urls and glob). The annotation of `<dir>/Img/<stem>.jpg` is
`<dir>/GT/<stem>.txt`: comma-separated text without a header row. Line 1 is `n_cells,width,height`; every
further line is one cell, `id,class,comment,shape,n_points,x1,y1,x2,y2,...` in pixels of the image, `shape`
being `Polygon` (an outline) or `Point` (one point). `params.shape` names the one the array draws: polygons are
filled, points mark their pixel or a disc of `params.radius` around it. A pixel holds the cell's 1-based line
number in its file (`label: instance`) or the 1-based position of its class in `params.classes`
(`label: class`), and 0 where there is no cell.

`open_array` reads each zip's directory and the first image's frame header (no pixel is decoded). `read` reads
the GT files of the planes it is asked for and draws the cells that reach into the region it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LABELS = ("instance", "class")
SHAPES = ("Polygon", "Point")       # the shape words of a GT file, as the files spell them
MAX_RADIUS = 255                    # keeps a squared distance inside uint16
MAX_IDS = 65535                     # uint16 instance ids
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
HEAD = 1 << 16      # bytes of a JPEG inflated for its frame header before the whole member is read

File = tuple[ZipFile, str, str, str]                # an open zip, its url, the image member, its GT member
Cell = tuple[int, str, str, np.ndarray, np.ndarray]  # 1-based cell line number, class, shape, xs, ys (pixels)
Span = tuple[int, int, int | slice]                 # first index, one past the last, the index within that run


def _frame(data: bytes) -> tuple[int, int] | None:
    """(Y, X) from the frame header in a JPEG's leading bytes; None when `data` holds none."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 9 > len(data):
                break
            return int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big")
        elif marker == 0xDA:                                        # start of scan: no frame header before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _grid(f: File) -> tuple[int, int]:
    """(Y, X) of image `f` from its frame header; no pixel is decoded."""
    name = f"{f[1]}::{f[2]}"
    with f[0].open(f[2]) as fh:
        data = fh.read(HEAD)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r}); params.glob must match the images")
        frame = _frame(data) or _frame(data + fh.read())
    if frame is None or 0 in frame:
        raise ValueError(f"{name}: no JPEG frame header with a size found ({frame})")
    return frame


def _gt_name(image: str) -> str:
    """`<dir>/GT/<stem>.txt` for `<dir>/Img/<stem>.<ext>`."""
    parts = image.split("/")
    if len(parts) < 2 or parts[-2] != "Img":
        raise ValueError(f"{image!r} is not in an Img/ folder, so it has no GT/<stem>.txt beside it; params.glob "
                         "must match the images, e.g. 'Polygon Set/*/Img/*.jpg'")
    return "/".join(parts[:-2] + ["GT", parts[-1].rsplit(".", 1)[0] + ".txt"])


def _text(f: File) -> str:
    return f[0].read(f[3]).decode("utf-8-sig")      # zipfile inflates the member and checks its CRC


def _offers(text: str) -> str:
    """The classes and shapes of a GT file with their line counts, for an error that names the choices."""
    fields = [line.split(",") for line in text.splitlines()[1:] if line.strip()]
    classes = Counter(f[1].strip() for f in fields if len(f) > 3)
    shapes = Counter(f[3].strip() for f in fields if len(f) > 3)
    return f"classes {dict(classes)}, shapes {dict(shapes)}"


def _cells(text: str, where: str, yx: tuple[int, int], sizes: list[list[int]]) -> list[Cell]:
    """The cell lines of one GT file, checked against its line 1 and against the image's grid `yx`."""
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not lines:
        raise ValueError(f"{where} is empty: it has no line 1 'n_cells,width,height'")
    first = [t.strip() for t in lines[0][1].split(",")]
    if len(first) != 3 or not all(t.isdecimal() for t in first):
        raise ValueError(f"{where} line {lines[0][0]}: {lines[0][1][:80]!r} is not 'n_cells,width,height'")
    count, width, height = (int(t) for t in first)
    if (height, width) != yx and [width, height] not in sizes:
        raise ValueError(f"{where} line 1 gives width {width}, height {height}; the image is {yx[1]} wide and "
                         f"{yx[0]} high. If line 1 is a slip of the file and its coordinates are the image's "
                         f"pixels, add [{width}, {height}] to params.line1_sizes")
    if count != len(lines) - 1:
        raise ValueError(f"{where}: line 1 counts {count} cells, the file has {len(lines) - 1} cell lines")
    cells: list[Cell] = []
    for ordinal, (number, line) in enumerate(lines[1:], 1):
        at = f"{where} line {number}"
        fields = [t.strip() for t in line.rstrip(",").split(",")]
        if len(fields) < 5 or fields[3] not in SHAPES:
            raise ValueError(f"{at}: {line[:80]!r} is not 'id,class,comment,shape,n_points,x1,y1,...' with shape "
                             f"one of {SHAPES}")
        kind, shape = fields[1], fields[3]
        try:
            n, v = int(fields[4]), np.array([float(t) for t in fields[5:]])
        except ValueError:
            raise ValueError(f"{at}: {line[:80]!r} has a point count or a coordinate that is not a number") from None
        if len(v) != 2 * n or not np.isfinite(v).all():
            raise ValueError(f"{at}: n_points is {n}, followed by {len(v)} numbers ({len(v) / 2:g} x y pairs)"
                             + ("" if np.isfinite(v).all() else ", not all finite"))
        if n != 1 if shape == "Point" else n < 3:
            raise ValueError(f"{at}: a {shape} of {n} points; a Point has 1 and a Polygon 3 or more")
        xs, ys = v[0::2], v[1::2]
        # a Polygon's corner may lie on the far edge; a Point names the pixel it lies in
        far = (yx[1], yx[0]) if shape == "Polygon" else (np.nextafter(yx[1], 0), np.nextafter(yx[0], 0))
        if xs.min() < 0 or ys.min() < 0 or xs.max() > far[0] or ys.max() > far[1]:
            raise ValueError(f"{at}: x {xs.min():g}..{xs.max():g}, y {ys.min():g}..{ys.max():g} leaves the image "
                             f"({yx[1]} wide, {yx[0]} high); the coordinates must be pixels of the image")
        cells.append((ordinal, kind, shape, xs, ys))
    return cells


def _inside(xs: np.ndarray, ys: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Which pixels of rows y0..y1, columns x0..x1 have their centre inside the closed polygon: a nonzero winding
    number. Pixel (r, c) spans [c, c + 1) x [r, r + 1), its centre is (c + 0.5, r + 0.5)."""
    px = np.arange(x0, x1) + 0.5
    wind = np.zeros((y1 - y0, x1 - x0), np.int16)
    for xa, ya, xb, yb in zip(xs.tolist(), ys.tolist(), np.roll(xs, -1).tolist(), np.roll(ys, -1).tolist()):
        if ya == yb:
            continue
        # the rows whose centre line the edge crosses: min(ya, yb) <= r + 0.5 < max(ya, yb)
        r0 = max(int(np.ceil(min(ya, yb) - 0.5)), y0)
        r1 = min(int(np.ceil(max(ya, yb) - 0.5)), y1)
        if r0 >= r1:
            continue
        py = np.arange(r0, r1)[:, None] + 0.5
        left = px[None, :] < xa + (xb - xa) * (py - ya) / (yb - ya)     # the centre is left of the crossing
        wind[r0 - y0:r1 - y0] += left if yb > ya else -left.astype(np.int16)
    return wind != 0


def _span(index: int | slice, n: int) -> Span:
    """An index into an axis of length n as the run [lo, hi) it reaches and the index within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]                 # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


class _Labels:
    def __init__(self, files: list[File], yx: tuple[int, int], label: str, shape: str, classes: list[str],
                 skip: list[str], radius: int, sizes: list[list[int]]):
        self._files, self._yx, self._label, self._shape = files, yx, label, shape
        self._classes, self._skip, self._sizes = classes, skip, sizes
        d = np.arange(-radius, radius + 1, dtype=np.int32) ** 2
        self._radius, self._d2 = radius, (d[:, None] + d[None, :]).astype(np.uint16)
        self._last: tuple[int, list[tuple[int, np.ndarray, np.ndarray]]] | None = None   # the last plane's cells
        n = len(files)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + yx
        self.dtype = np.dtype("uint16" if label == "instance" else "uint8")
        self.voxel_size_nm = None       # neither the GT files nor a JPEG state a pixel size
        self.access = "plane"           # one GT file per plane, read whole for any region of it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._files)
        if "z" not in self.axes:
            return self._draw(0, y0, y1, x0, x1)[ly, lx]
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._draw(range(n)[z], y0, y1, x0, x1)[ly, lx]      # IndexError when out of range, like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[ly, lx] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[ly, lx]         # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _painted(self, k: int) -> list[tuple[int, np.ndarray, np.ndarray]]:
        """(value, xs, ys) of the cells of plane k that are drawn, in drawing order."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._files[k]
        where, text = f"{f[1]}::{f[3]}", _text(f)
        cells = _cells(text, where, self._yx, self._sizes)
        other = sorted({c[2] for c in cells} - {self._shape})
        if other:
            raise ValueError(f"{where} has {other[0]} lines, params.shape is {self._shape!r}: one array draws one "
                             f"shape. The file has {_offers(text)}")
        unknown = sorted({c[1] for c in cells} - set(self._classes) - set(self._skip))
        if unknown:
            raise ValueError(f"{where}: class {unknown[0]!r} is in neither params.classes {self._classes} nor "
                             f"params.skip {self._skip}. The file has {_offers(text)}")
        if cells and self._label == "instance" and cells[-1][0] > MAX_IDS:
            raise ValueError(f"{where}: {cells[-1][0]} cells do not fit uint16 instance ids")
        kept = [(c[0] if self._label == "instance" else self._classes.index(c[1]) + 1, c[3], c[4])
                for c in cells if c[1] in self._classes]
        if self._shape == "Polygon":    # the larger outline first, so that a smaller one is drawn over it
            area = [abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1)))) for _, xs, ys in kept]
            kept = [kept[i] for i in sorted(range(len(kept)), key=lambda i: -area[i])]
        self._last = (k, kept)
        return kept

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the cells that reach into them are drawn."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        if self._shape == "Polygon":
            for value, xs, ys in self._painted(k):
                a0, a1 = max(int(np.floor(ys.min())), y0), min(int(np.ceil(ys.max())), y1)
                b0, b1 = max(int(np.floor(xs.min())), x0), min(int(np.ceil(xs.max())), x1)
                if a0 < a1 and b0 < b1:
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = value
            return out
        r = self._radius
        best = np.full(out.shape, r * r + 1, np.uint16)     # squared distance to the nearest point so far
        for value, xs, ys in self._painted(k):
            y, x = int(ys[0]), int(xs[0])                   # the pixel the point lies in
            a0, a1, b0, b1 = max(y - r, y0), min(y + r + 1, y1), max(x - r, x0), min(x + r + 1, x1)
            if a0 < a1 and b0 < b1:
                d2 = self._d2[a0 - y + r:a1 - y + r, b0 - x + r:b1 - x + r]
                near = d2 < best[a0 - y0:a1 - y0, b0 - x0:b1 - x0]     # the earlier line keeps a tie
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][near] = value
                best[a0 - y0:a1 - y0, b0 - x0:b1 - x0][near] = d2[near]
        return out


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _names(value: object) -> bool:
    return (isinstance(value, list) and len(set(map(str, value))) == len(value)
            and all(isinstance(v, str) and v for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, label, shape, classes = p.get("glob"), p.get("label"), p.get("shape"), p.get("classes")
    skip, radius, sizes = p.get("skip") or [], p.get("radius"), p.get("line1_sizes") or []
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be an image member pattern such as 'Polygon Set/*/Img/*.jpg', got {glob!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls or len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) must name at least one zip, each once")
    files: list[File] = []
    orphans: list[str] = []
    for url in urls:
        z = _open_zip(url, io)
        members = set(z.namelist())
        names = sorted(n for n in members if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches {glob!r}")
        files += [(z, url, n, _gt_name(n)) for n in names]      # raises for an image that is not in Img/
        orphans += [f"{url}::{n}" for n in names if _gt_name(n) not in members]
    if orphans:     # an image without a GT file was not annotated: an empty plane would say it holds no cell
        raise ValueError(f"{len(orphans)} of the {len(files)} images matching {glob!r} have no GT/<stem>.txt "
                         f"beside their Img/ folder, e.g. {orphans[:3]}; narrow params.glob to the annotated images")

    def offers() -> str:    # read only for an error: what the first GT file has to choose from
        return f"{files[0][1]}::{files[0][3]} has {_offers(_text(files[0]))}"

    if label not in LABELS:
        raise ValueError(f"params.label must be one of {LABELS}, got {label!r}")
    if shape not in SHAPES:
        raise ValueError(f"params.shape must be one of {SHAPES}, the shape the GT files' lines have, got "
                         f"{shape!r}; {offers()}")
    if not _names(classes) or not classes or len(classes) > 255:
        raise ValueError(f"params.classes must list the classes to draw (1 to 255 distinct names, in class id "
                         f"order), got {classes!r}; {offers()}")
    if not _names(skip) or set(skip) & set(classes):
        raise ValueError(f"params.skip must list distinct class names that are not in params.classes, got {skip!r}")
    if shape == "Polygon" and radius is not None:
        raise ValueError(f"params.radius is the size of a Point's disc; drop it with shape 'Polygon', got {radius!r}")
    radius = 0 if radius is None else radius
    if type(radius) is not int or not 0 <= radius <= MAX_RADIUS:
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS}, got {radius!r}")
    if not (isinstance(sizes, list) and all(isinstance(s, list) and len(s) == 2 and all(type(n) is int for n in s)
                                            for s in sizes)):
        raise ValueError(f"params.line1_sizes must be a list of [width, height] pairs, got {sizes!r}")
    return _Labels(files, _grid(files[0]), label, shape, classes, skip, radius, sizes)
