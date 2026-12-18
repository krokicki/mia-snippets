"""A label only: the NLM malaria annotation text files with Circle rows, drawn on the grid of the JPEG images
of a zip that they annotate.

Each url names one zip; `params.glob` picks the images inside it, one per z plane, sorted by member name (the
planes of `jpeg-zip-glob` with the same urls and glob). Images and annotations lie in parallel folder trees: the
annotation of `<a>/<image_folder>/<b>/<stem>.jpg` is `<a>/<annotation_folder>/<b>/<stem>.txt`, or the same name
with the underscores of the stem left out. An annotation file is comma-separated text without a header row. Line
1 is `n,width,height`; every further line is one object, `id,class,comment,shape,n_points,x1,y1,x2,y2,...` in
pixels of the stored image. A `Circle` has 2 points, its centre and one point on its circumference, and is drawn
as the filled disc of that radius; a `Polygon` is an outline and is filled. A pixel holds the object's 1-based
line number in its file, and 0 where there is no object.

`open_array` reads each zip's directory and the first image's frame header (no pixel is decoded). `read` reads,
for each plane it is asked for, that image's frame header and its annotation file, and draws the objects that
reach into the region it is asked for.
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

DRAWN = ("Circle", "Polygon")       # the shape words this snippet draws, as the files spell them
MAX_IDS = 65535                     # uint16 instance ids
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
STEP = 1 << 15      # a JPEG is inflated this many bytes at a time until its frame header is found

File = tuple[ZipFile, str, str, str]                # an open zip, its url, the image member, its annotation member
Row = tuple[int, str, str, np.ndarray, np.ndarray]  # 1-based object line number, class, shape, xs, ys (pixels)
Shape = tuple[int, str, np.ndarray, np.ndarray]     # the id drawn, shape, xs, ys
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
    """(Y, X) of image `f` as stored, from its frame header; no pixel is decoded."""
    name = f"{f[1]}::{f[2]}"
    with f[0].open(f[2]) as fh:
        data = fh.read(STEP)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{name} is not a JPEG (starts {data[:4]!r}); params.glob must match the images")
        frame = _frame(data)
        while frame is None:            # a long EXIF block (a thumbnail) pushes the frame header further
            more = fh.read(STEP)
            if not more:
                break
            data += more
            frame = _frame(data)
    if frame is None or 0 in frame:
        raise ValueError(f"{name}: no JPEG frame header with a size found ({frame})")
    return frame


def _candidates(image: str, image_folder: str, annotation_folder: str) -> list[str]:
    """The member names the annotation of `image` may have: `image_folder` replaced by `annotation_folder` in
    its path and its extension by .txt, the stem as it is or without its underscores."""
    parts = image.split("/")
    at = [i for i, part in enumerate(parts[:-1]) if part == image_folder]
    if len(at) != 1:
        raise ValueError(f"image {image!r} has {len(at)} folders named {image_folder!r} (params.image_folder) in "
                         f"its path; it must have exactly one, which params.annotation_folder replaces. Its "
                         f"folders are {parts[:-1]}")
    stem = parts[-1].rsplit(".", 1)[0]
    head = parts[:at[0]] + [annotation_folder] + parts[at[0] + 1:-1]
    return ["/".join(head + [s + ".txt"]) for s in dict.fromkeys((stem, stem.replace("_", "")))]


def _siblings(image: str, members: set[str]) -> dict[str, list[str]]:
    """For an error that names the choices: each folder of `image`'s path that has a sibling folder holding .txt
    members under the same sub-folders, with those siblings (image_folder -> the annotation_folder choices)."""
    parts = image.split("/")[:-1]
    texts = [m.split("/")[:-1] for m in members if m.lower().endswith(".txt")]
    found: dict[str, list[str]] = {}
    for i, part in enumerate(parts):
        beside = sorted({t[i] for t in texts if len(t) == len(parts) and t[:i] == parts[:i]
                         and t[i + 1:] == parts[i + 1:] and t[i] != part})
        if beside:
            found[part] = beside
    return found


def _text(f: File) -> str:
    return f[0].read(f[3]).decode("utf-8-sig", errors="replace")    # zipfile inflates the member, checks its CRC


def _offers(text: str) -> str:
    """The classes and shapes of an annotation file with their line counts, for an error that names the choices."""
    fields = [line.split(",") for line in text.splitlines()[1:] if line.strip()]
    classes = Counter(f[1].strip() for f in fields if len(f) > 3)
    shapes = Counter(f[3].strip() for f in fields if len(f) > 3)
    return f"classes {dict(classes)}, shapes {dict(shapes)}"


def _rows(text: str, where: str, yx: tuple[int, int]) -> list[Row]:
    """The object lines of one annotation file, checked against its line 1 and line 1 against the grid `yx`."""
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not lines:
        raise ValueError(f"{where} is empty: it has no line 1 'n,width,height'")
    first = [t.strip() for t in lines[0][1].split(",")]
    if len(first) != 3 or not all(t.isdecimal() for t in first):
        raise ValueError(f"{where} line {lines[0][0]}: {lines[0][1][:80]!r} is not 'n,width,height'")
    count, width, height = (int(t) for t in first)
    if (height, width) != yx:
        raise ValueError(f"{where} line 1 gives width {width}, height {height}; its image is stored {yx[1]} wide "
                         f"and {yx[0]} high (JPEG frame header, EXIF orientation not applied), so the "
                         "coordinates are not pixels of the stored image")
    if count != len(lines) - 1:
        raise ValueError(f"{where}: line 1 counts {count} objects, the file has {len(lines) - 1} object lines")
    rows: list[Row] = []
    for ordinal, (number, line) in enumerate(lines[1:], 1):
        at = f"{where} line {number}"
        fields = [t.strip() for t in line.rstrip(",").split(",")]
        if len(fields) < 5 or not fields[1] or not fields[3]:
            raise ValueError(f"{at}: {line[:80]!r} is not 'id,class,comment,shape,n_points,x1,y1,...'")
        try:
            n, v = int(fields[4]), np.array([float(t) for t in fields[5:]])
        except ValueError:
            raise ValueError(f"{at}: {line[:80]!r} has a point count or a coordinate that is not a number") from None
        if n < 1 or len(v) != 2 * n or not np.isfinite(v).all():
            raise ValueError(f"{at}: n_points is {n}, followed by {len(v)} numbers ({len(v) / 2:g} x y pairs)"
                             + ("" if np.isfinite(v).all() else ", not all finite"))
        rows.append((ordinal, fields[1], fields[3], v[0::2], v[1::2]))
    return rows


def _area(shape: str, xs: np.ndarray, ys: np.ndarray) -> float:
    if shape == "Circle":
        return float(np.pi * ((xs[1] - xs[0]) ** 2 + (ys[1] - ys[0]) ** 2))
    return abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1)))) / 2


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
    def __init__(self, files: list[File], yx: tuple[int, int], classes: list[str], skip: list[str]):
        self._files, self._yx, self._classes, self._skip = files, yx, classes, skip
        self._sized = {0}                                   # the planes whose image has the grid's size
        self._last: tuple[int, list[Shape]] | None = None   # the last plane's shapes
        n = len(files)
        self.axes = ("z" if n > 1 else "") + "yx"
        self.shape = ((n,) if n > 1 else ()) + yx
        self.dtype = np.dtype("uint16")
        self.voxel_size_nm = None       # neither the annotation files nor a JPEG state a pixel size
        self.access = "plane"           # one annotation file per plane, read whole for any region of it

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

    def _shapes(self, k: int) -> list[Shape]:
        """(id, shape, xs, ys) of the objects of plane k that are drawn, in drawing order."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._files[k]
        if k not in self._sized:        # the grid is the first image's: an image of another size has no plane in it
            yx = _grid(f)
            if yx != self._yx:
                raise ValueError(f"{f[1]}::{f[2]} is stored {yx[1]} wide and {yx[0]} high, the first image "
                                 f"({self._files[0][2]}) {self._yx[1]} wide and {self._yx[0]} high: all images "
                                 "of one array must have one size; narrow params.glob to the images of one size")
            self._sized.add(k)
        where, text = f"{f[1]}::{f[3]}", _text(f)
        rows = _rows(text, where, self._yx)
        unknown = sorted({r[1] for r in rows} - set(self._classes) - set(self._skip))
        if unknown:
            raise ValueError(f"{where}: class {unknown[0]!r} is in neither params.classes {self._classes} nor "
                             f"params.skip {self._skip}. The file has {_offers(text)}")
        if len(rows) > MAX_IDS:
            raise ValueError(f"{where}: {len(rows)} objects do not fit uint16 instance ids")
        height, width = self._yx
        kept: list[Shape] = []
        for ordinal, kind, shape, xs, ys in rows:
            if kind not in self._classes:
                continue
            at = f"{where} object {ordinal}"
            if shape not in DRAWN or (len(xs) != 2 if shape == "Circle" else len(xs) < 3):
                raise ValueError(f"{at}: a {shape} of {len(xs)} points of class {kind!r}. This snippet draws "
                                 f"{DRAWN[0]} lines of 2 points (centre, a point on the circumference) and "
                                 f"{DRAWN[1]} lines of 3 or more; list a class it cannot draw in params.skip. "
                                 f"The file has {_offers(text)}")
            if shape == "Circle":       # the centre names a pixel; the circumference point only gives the radius
                inside = 0 <= xs[0] < width and 0 <= ys[0] < height
            else:                       # a corner may lie on the far edge
                inside = xs.min() >= 0 and ys.min() >= 0 and xs.max() <= width and ys.max() <= height
            if not inside:
                what = (f"a Circle whose centre ({xs[0]:g}, {ys[0]:g}) lies" if shape == "Circle" else
                        f"a Polygon with x {xs.min():g}..{xs.max():g}, y {ys.min():g}..{ys.max():g} that reaches")
                raise ValueError(f"{at}: {what} outside the image ({width} wide, {height} high); the coordinates "
                                 "must be pixels of the stored image")
            kept.append((ordinal, shape, xs, ys))
        # the larger shape first, so that a smaller one is drawn over it (the later line when areas are equal)
        area = [_area(shape, xs, ys) for _, shape, xs, ys in kept]
        kept = [kept[i] for i in sorted(range(len(kept)), key=lambda i: -area[i])]
        self._last = (k, kept)
        return kept

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the objects that reach into them are drawn."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        for value, shape, xs, ys in self._shapes(k):
            if shape == "Polygon":
                a0, a1 = max(int(np.floor(ys.min())), y0), min(int(np.ceil(ys.max())), y1)
                b0, b1 = max(int(np.floor(xs.min())), x0), min(int(np.ceil(xs.max())), x1)
                if a0 < a1 and b0 < b1:
                    out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_inside(xs, ys, a0, a1, b0, b1)] = value
                continue
            cx, cy = float(xs[0]), float(ys[0])
            r2 = (float(xs[1]) - cx) ** 2 + (float(ys[1]) - cy) ** 2
            r = r2 ** 0.5
            # a pixel is in the disc when its centre (c + 0.5, r + 0.5) is no further than the radius from (cx, cy)
            a0, a1 = max(int(np.floor(cy - r)), y0), min(int(np.ceil(cy + r)), y1)
            b0, b1 = max(int(np.floor(cx - r)), x0), min(int(np.ceil(cx + r)), x1)
            if a0 < a1 and b0 < b1:
                dy, dx = np.arange(a0, a1)[:, None] + 0.5 - cy, np.arange(b0, b1)[None, :] + 0.5 - cx
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][dy * dy + dx * dx <= r2] = value
            py, px = int(cy), int(cx)   # the pixel the centre lies in, so that the smallest circle leaves a mark
            if r2 < 0.5 and y0 <= py < y1 and x0 <= px < x1:
                out[py - y0, px - x0] = value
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


def _folder(value: object) -> bool:
    return isinstance(value, str) and bool(value) and "/" not in value


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, classes, skip = p.get("glob"), p.get("classes"), p.get("skip") or []
    image_folder, annotation_folder = p.get("image_folder"), p.get("annotation_folder")
    if not isinstance(glob, str) or not glob:
        raise ValueError("params.glob must be an image member pattern such as "
                         f"'NIH-NLM-ThickBloodSmearsPV/All_PvTk/*/*.jpg', got {glob!r}")
    for url in src.urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the images (at most one '::'); the pattern "
                             "for the images inside it goes in params.glob")
    urls = [u for url in src.urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if not urls or len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) must name at least one zip, each once")
    zips: list[tuple[ZipFile, str, set[str], list[str]]] = []
    for url in urls:
        z = _open_zip(url, io)
        members = set(z.namelist())
        names = sorted(n for n in members if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches {glob!r}")
        zips.append((z, url, members, names))
    if not _folder(image_folder) or not _folder(annotation_folder):
        raise ValueError(f"params.image_folder and params.annotation_folder must each be one folder name: the "
                         f"folder of the images' path that the annotations' path replaces, and its replacement, "
                         f"got {image_folder!r} and {annotation_folder!r}. The first image is {zips[0][3][0]!r}; "
                         f"its folders with a sibling that holds .txt files under the same sub-folders "
                         f"(image_folder: [annotation_folder choices]): {_siblings(zips[0][3][0], zips[0][2])}")
    files: list[File] = []
    orphans: list[tuple[str, str, set[str]]] = []
    for z, url, members, names in zips:
        taken: dict[str, str] = {}
        for name in names:
            found = [c for c in _candidates(name, image_folder, annotation_folder) if c in members]
            if len(found) > 1:
                raise ValueError(f"{url}::{name} has two annotation files, {found}: with and without the "
                                 "underscores of its name; which one is its annotation is not known")
            if not found:
                orphans.append((url, name, members))
                continue
            if found[0] in taken:
                raise ValueError(f"{url}::{found[0]} is the annotation file of two images, {taken[found[0]]!r} "
                                 f"and {name!r} (names that differ only by underscores)")
            taken[found[0]] = name
            files.append((z, url, name, found[0]))
    if orphans:     # an image without an annotation file was not annotated: an empty plane would say it holds nothing
        raise ValueError(f"{len(orphans)} of the {len(files) + len(orphans)} images matching {glob!r} have no "
                         f"annotation file ({annotation_folder!r} in place of {image_folder!r} in the image's "
                         f"path, <stem>.txt or the stem without its underscores), e.g. "
                         f"{[f'{url}::{name}' for url, name, _ in orphans[:3]]}. Folders beside the first such "
                         f"image's that hold .txt files: {_siblings(orphans[0][1], orphans[0][2])}; otherwise "
                         "narrow params.glob to the annotated images")
    if not _names(classes) or not classes:
        raise ValueError(f"params.classes must list the classes to draw (distinct names, as the files spell "
                         f"them), got {classes!r}; {files[0][1]}::{files[0][3]} has {_offers(_text(files[0]))}")
    if not _names(skip) or set(skip) & set(classes):
        raise ValueError(f"params.skip must list distinct class names that are not in params.classes, got {skip!r}")
    return _Labels(files, _grid(files[0]), classes, skip)
