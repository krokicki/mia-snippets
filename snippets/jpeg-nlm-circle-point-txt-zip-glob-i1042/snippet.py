"""The JPEG images of a zip that have an NLM malaria annotation text file in a folder tree beside them, and the
Circle and Point rows of those files drawn on the images' grid.

Each url names one zip; `params.glob` picks the images inside it, one per z plane, sorted by member name. The
annotation of image `<path>/<stem>.jpg` is the member `<annotations>/<path>/<stem>.txt`: the image's own path
under the folder `params.annotations`. An image without such a member was not annotated; `params.unannotated`
says whether it is left out of the planes ('drop') or kept as a plane without objects ('empty'). `params.read`
chooses what the array is: 'image', the decoded JPEGs of those planes (a raw), or 'instance', their annotations
(a label), so that a raw and its labels bound with the same urls, glob, annotations and unannotated have the
same planes.

An annotation file is comma-separated text without a header row. Line 1 is `n,width,height` of the image as
stored; every further line is one object, `id,class,comment,shape,n_points,x1,y1[,x2,y2]` in pixels of the
stored image (EXIF orientation not applied). A `Circle` has 2 points, its centre and one point on its
circumference, and is drawn as the filled disc of that radius; a `Point` has 1 and marks its pixel, or a disc of
`params.radius` around it. A pixel holds the object's 1-based line number in its file, 0 where there is none.

`open_array` reads each zip's directory and the first image's frame header (no pixel is decoded). `read` decodes
the images of the planes it is asked for ('image'), or reads their frame headers and annotation files and draws
the objects that reach into the region it is asked for ('instance').
"""
from collections import Counter
from fnmatch import fnmatchcase
from zipfile import ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

READS = ("image", "instance")
UNANNOTATED = ("drop", "empty")
POINTS = {"Circle": 2, "Point": 1}  # the shape words this snippet draws, as the files spell them, and their points
MAX_IDS = 65535                     # uint16 instance ids
MAX_RADIUS = 255
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
STEP = 1 << 15      # a JPEG is inflated this many bytes at a time until its frame header is found

File = tuple[ZipFile, str, str, str | None]     # an open zip, its url, the image member, its annotation member
Frame = tuple[int, int, int, int]               # Y, X, samples per pixel, bits per sample
Row = tuple[int, str, str, tuple[float, ...]]   # 1-based object line number, class, shape, x1, y1[, x2, y2]
Disc = tuple[int, float, float, float]          # the id drawn, centre x, centre y, squared radius (pixels)
Span = tuple[int, int, int | slice]             # first index, one past the last, the index within that run


def _frame(data: bytes) -> Frame | None:
    """(Y, X, samples, bits) from the frame header in a JPEG's leading bytes; None when `data` holds none."""
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                                          # a fill byte before the marker
            pos += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:      # markers without a length
            pos += 2
        elif marker in SOF:
            if pos + 10 > len(data):
                break
            return (int.from_bytes(data[pos + 5:pos + 7], "big"), int.from_bytes(data[pos + 7:pos + 9], "big"),
                    data[pos + 9], data[pos + 4])
        elif marker == 0xDA:                                        # start of scan: no frame header before it
            break
        else:
            pos += 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
    return None


def _name(f: File) -> str:
    return f"{f[1]}::{f[2]}"


def _header(f: File) -> Frame:
    """The frame header of image `f` as stored; no pixel is decoded."""
    with f[0].open(f[2]) as fh:
        data = fh.read(STEP)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{_name(f)} is not a JPEG (starts {data[:4]!r}); params.glob must match the images")
        frame = _frame(data)
        while frame is None:            # a long EXIF block (a thumbnail) pushes the frame header further
            more = fh.read(STEP)
            if not more:
                break
            data += more
            frame = _frame(data)
    if frame is None or 0 in frame[:2]:
        raise ValueError(f"{_name(f)}: no JPEG frame header with a size found ({frame})")
    return frame


def _same_size(f: File, first: File, yx: tuple[int, int]) -> None:
    got = _header(f)[:2]
    if got != yx:
        raise ValueError(f"{_name(f)} is stored {got[1]} wide and {got[0]} high, the first image ({first[2]}) "
                         f"{yx[1]} wide and {yx[0]} high: all images of one array must have one size; narrow "
                         "params.glob to the images of one size")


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


class _Planes:
    """One plane per file along z (no z for one file); a subclass gives the axes after z and one plane's cut."""

    def __init__(self, files: list[File], tail_axes: str, tail_shape: tuple[int, ...], dtype: str):
        self._files = files
        n = len(files)
        self.axes = ("z" if n > 1 else "") + tail_axes
        self.shape = ((n,) if n > 1 else ()) + tail_shape
        self._tail = tail_shape
        self.dtype = np.dtype(dtype)
        self.voxel_size_nm = None       # neither a JPEG (its density is a print size) nor an annotation file says
        self.access = "plane"           # one file per plane: any region of it costs that whole file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        n = len(self._files)
        if "z" not in self.axes:
            return self._cut(0, region)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._cut(range(n)[z], region)       # IndexError when out of range, like numpy
        planes = [self._cut(k, region) for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        index = tuple(region.get(a, slice(None)) for a in self.axes[1:])    # an empty z range, as numpy
        return np.empty((0, *np.empty(self._tail, self.dtype)[index].shape), self.dtype)

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        raise NotImplementedError


class _Images(_Planes):
    def __init__(self, files: list[File], frame: Frame):
        self._page = frame[:2] + ((frame[2],) if frame[2] > 1 else ())     # what every image must decode to
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded image: its c planes share it
        colour = frame[2] > 1
        super().__init__(files, "cyx" if colour else "yx", ((frame[2],) if colour else ()) + frame[:2], "uint8")

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        img = self._image(k)
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if img.ndim == 2:
            return img[y, x]
        c = region.get("c", slice(None))
        if isinstance(c, slice):
            return np.moveaxis(img[:, :, c], 2, 0)[:, y, x]
        return img[:, :, c][y, x]

    def _image(self, k: int) -> np.ndarray:
        """The decoded image of plane k, (Y, X) or (Y, X, 3), as stored: EXIF orientation is not applied."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._files[k]
        data = f[0].read(f[2])          # zipfile inflates the member and checks its CRC
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{_name(f)} is not a JPEG (starts {data[:4]!r}); params.glob must match the images")
        a = np.asarray(imagecodecs.jpeg_decode(data))
        if a.shape != self._page or a.dtype != self.dtype:
            raise ValueError(f"{_name(f)}: decoded as {a.dtype} {a.shape}, the first image's frame header "
                             f"({self._files[0][2]}) gives {self.dtype} {self._page}: all images of one array "
                             "must agree; narrow params.glob to the images of one size")
        self._last = (k, a)
        return a


def _text(f: File) -> str:
    return f[0].read(f[3]).decode("utf-8-sig", errors="replace")    # zipfile inflates the member, checks its CRC


def _offers(text: str) -> str:
    """The classes of an annotation file with their shapes and line counts, for an error that names the choices."""
    fields = [[t.strip() for t in line.split(",")] for line in text.splitlines()[1:] if line.strip()]
    return f"class, shape: lines {dict(Counter((f[1], f[3]) for f in fields if len(f) > 3))}"


def _rows(text: str, where: str, yx: tuple[int, int], count_over: int) -> list[Row]:
    """The object lines of one annotation file, checked against its line 1 and line 1 against the grid `yx`."""
    lines = [(number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()]
    if not lines:
        raise ValueError(f"{where} is empty: it has no line 1 'n,width,height'")
    first = [t.strip() for t in lines[0][1].split(",")]
    if len(first) != 3 or not all(t.isdecimal() for t in first):
        raise ValueError(f"{where} line {lines[0][0]}: {lines[0][1][:80]!r} is not 'n,width,height'")
    count, width, height = (int(t) for t in first)
    if (height, width) != yx:
        raise ValueError(f"{where} line 1 gives {width},{height} after the count; its image is stored {yx[1]} "
                         f"wide and {yx[0]} high (JPEG frame header, EXIF orientation not applied), and line 1 of "
                         f"a file written on that grid is n,{yx[1]},{yx[0]}. The coordinates are then not pixels "
                         "of the stored image (a file written on the rotated view of a photo, say)")
    over = count - (len(lines) - 1)
    if not 0 <= over <= count_over:
        raise ValueError(f"{where}: line 1 counts {count} objects, the file has {len(lines) - 1} object lines. "
                         + (f"params.count_over (now {count_over}) is how many more objects line 1 may count "
                            f"than the file holds; {over} lets this file through" if over > 0 else
                            "A file with more lines than it counts is not read"))
    rows: list[Row] = []
    for ordinal, (number, line) in enumerate(lines[1:], 1):
        at = f"{where} line {number}"
        fields = [t.strip() for t in line.rstrip(",").split(",")]
        if len(fields) < 5 or not fields[1] or not fields[3]:
            raise ValueError(f"{at}: {line[:80]!r} is not 'id,class,comment,shape,n_points,x1,y1,...'")
        try:
            n, v = int(fields[4]), tuple(float(t) for t in fields[5:])
        except ValueError:
            raise ValueError(f"{at}: {line[:80]!r} has a point count or a coordinate that is not a number") from None
        if n < 1 or len(v) != 2 * n or not np.isfinite(v).all():
            raise ValueError(f"{at}: n_points is {n}, followed by {len(v)} numbers ({len(v) / 2:g} x y pairs)"
                             + ("" if np.isfinite(v).all() else ", not all finite"))
        rows.append((ordinal, fields[1], fields[3], v))
    return rows


class _Labels(_Planes):
    def __init__(self, files: list[File], yx: tuple[int, int], classes: list[str], skip: list[str], radius: int,
                 count_over: int):
        self._yx, self._classes, self._skip, self._radius, self._over = yx, classes, skip, radius, count_over
        self._sized = {0}                                   # the planes whose image has the grid's size
        self._last: tuple[int, list[Disc]] | None = None    # the last plane's discs
        super().__init__(files, "yx", yx, "uint16")

    def _discs(self, k: int) -> list[Disc]:
        """(id, centre x, centre y, squared radius) of the objects of plane k that are drawn, in drawing order."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        f = self._files[k]
        if k not in self._sized:        # the grid is the first image's: an image of another size has no plane in it
            _same_size(f, self._files[0], self._yx)
            self._sized.add(k)
        kept: list[Disc] = []
        if f[3] is not None:            # None: an image without an annotation file, kept by unannotated 'empty'
            where, text = f"{f[1]}::{f[3]}", _text(f)
            rows = _rows(text, where, self._yx, self._over)
            unknown = sorted({r[1] for r in rows} - set(self._classes) - set(self._skip))
            if unknown:
                raise ValueError(f"{where}: class {unknown[0]!r} is in neither params.classes {self._classes} nor "
                                 f"params.skip {self._skip}. The file has {_offers(text)}")
            if len(rows) > MAX_IDS:
                raise ValueError(f"{where}: {len(rows)} objects do not fit uint16 instance ids")
            height, width = self._yx
            seen: set[tuple[str, str, tuple[float, ...]]] = set()
            for ordinal, kind, shape, v in rows:
                if kind not in self._classes:
                    continue
                at = f"{where} object {ordinal}"
                if POINTS.get(shape) != len(v) // 2:
                    raise ValueError(f"{at}: a {shape} of {len(v) // 2} points of class {kind!r}. This snippet "
                                     "draws Circle lines of 2 points (centre, a point on the circumference) and "
                                     "Point lines of 1; list a class it cannot draw in params.skip. The file has "
                                     f"{_offers(text)}")
                if not (0 <= v[0] < width and 0 <= v[1] < height):
                    raise ValueError(f"{at}: a {shape} at ({v[0]:g}, {v[1]:g}), outside the image ({width} wide, "
                                     f"{height} high); the coordinates must be pixels of the stored image")
                if (kind, shape, v) in seen:    # the same line written twice is one object: the first one's id
                    continue
                seen.add((kind, shape, v))
                if shape == "Circle":   # the second point only gives the radius and may lie anywhere
                    kept.append((ordinal, v[0], v[1], (v[2] - v[0]) ** 2 + (v[3] - v[1]) ** 2))
                else:                   # a marker about the centre of the pixel the point lies in
                    kept.append((ordinal, int(v[0]) + 0.5, int(v[1]) + 0.5, float(self._radius ** 2)))
            # the larger disc first, so that a smaller one is drawn over it (the later line when they are equal)
            kept.sort(key=lambda d: -d[3])
        self._last = (k, kept)
        return kept

    def _cut(self, k: int, region: dict[str, int | slice]) -> np.ndarray:
        """The region's rows and columns of plane k: only the objects that reach into them are drawn."""
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out[ly, lx]
        for value, cx, cy, r2 in self._discs(k):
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
        return out[ly, lx]


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be (a plain URL, a stored member of an outer zip), else staged
    whole (a deflated member of an outer zip, a server without Range)."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _stem(image: str) -> str:
    """An image's member path without the extension of its file name."""
    folder, _, name = image.rpartition("/")
    return image[:len(folder) + bool(folder)] + (name.rsplit(".", 1)[0] if "." in name[1:] else name)


def _folders(images: list[str], members: set[str]) -> dict[str, int]:
    """For an error that names the choices: each folder path F such that `F/<image path>.txt` is a member for
    some of `images`, with the number of images it holds a file for (the choices of params.annotations)."""
    stems = {_stem(image) for image in images}
    found: Counter[str] = Counter()
    for member in members:
        if member.endswith(".txt"):
            parts = member[:-4].split("/")
            found.update("/".join(parts[:i]) for i in range(1, len(parts)) if "/".join(parts[i:]) in stems)
    return dict(found.most_common(8))


def _names(value: object) -> bool:
    return (isinstance(value, list) and len(set(map(str, value))) == len(value)
            and all(isinstance(v, str) and v for v in value))


def _count(value: object, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= most


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, read, annotations, unannotated = p.get("glob"), p.get("read"), p.get("annotations"), p.get("unannotated")
    classes, skip = p.get("classes"), p.get("skip") or []
    radius, count_over = p.get("radius", 0), p.get("count_over", 0)
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be an image member pattern such as 'TF*/*.jpg', got {glob!r}")
    if read not in READS:
        raise ValueError(f"params.read must be one of {list(READS)}, got {read!r}: 'image' reads the JPEGs "
                         "themselves (a raw), 'instance' their annotation files as per-image object numbers (a "
                         "label). Give a raw and its labels the same urls, glob, annotations and unannotated")
    if read == "image" and any(k in p for k in ("classes", "skip", "radius", "count_over")):
        raise ValueError("params.classes, skip, radius and count_over say how the annotation files are drawn "
                         "(read 'instance'); drop them with read 'image'")
    if unannotated is not None and unannotated not in UNANNOTATED:
        raise ValueError(f"params.unannotated must be one of {list(UNANNOTATED)}, got {unannotated!r}")
    if not _count(radius, MAX_RADIUS) or not _count(count_over, MAX_IDS):
        raise ValueError(f"params.radius must be a whole number of pixels from 0 to {MAX_RADIUS} and "
                         f"params.count_over a whole number from 0, got {radius!r} and {count_over!r}")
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
    total = sum(len(names) for _, _, _, names in zips)
    choices = f"folders that hold <image path>.txt, with the number of the {total} images they hold one for: " \
              f"{ {url: _folders(names, members) for _, url, members, names in zips} }"
    if not isinstance(annotations, str) or not annotations.strip("/"):
        raise ValueError("params.annotations must be the folder that holds the annotation files under the images' "
                         "own paths (the annotation of <path>/<stem>.jpg is <annotations>/<path>/<stem>.txt), got "
                         f"{annotations!r}. The first image is {zips[0][3][0]!r}; {choices}")
    root = annotations.strip("/")
    files: list[File] = []
    orphans: list[str] = []
    for z, url, members, names in zips:
        for name in names:
            member = f"{root}/{_stem(name)}.txt"
            if member in members:
                files.append((z, url, name, member))
            elif unannotated == "empty":
                files.append((z, url, name, None))
            else:
                orphans.append(f"{url}::{name}")
    if not any(f[3] for f in files):
        raise ValueError(f"none of the {total} images matching {glob!r} has an annotation file "
                         f"{root}/<image path>.txt (the first would be {root}/{_stem(zips[0][3][0])}.txt); "
                         f"{choices}")
    if orphans and unannotated is None:
        raise ValueError(f"{len(orphans)} of the {total} images matching {glob!r} have no annotation file "
                         f"{root}/<image path>.txt, e.g. {orphans[:3]}. params.unannotated must say what becomes "
                         f"of them: 'drop' leaves them out, so the array has the {len(files)} annotated images "
                         "as its planes (read the raw with this snippet too, read 'image' and the same urls, glob, "
                         "annotations and unannotated: it then has the same planes); 'empty' keeps them as planes "
                         "without objects, which is only right where an image without a file holds no object")
    if read == "image":
        frame = _header(files[0])
        if frame[2] not in (1, 3) or frame[3] != 8:
            raise ValueError(f"{_name(files[0])}: {frame[2]} samples of {frame[3]} bits; this snippet reads grey "
                             "and three-sample JPEGs of 8 bits only")
        return _Images(files, frame)
    if not _names(classes) or not classes or not _names(skip) or set(skip) & set(classes):
        first = next(f for f in files if f[3])      # read only for this error, which names the choices
        raise ValueError("params.classes must list the classes to draw and params.skip those to leave out "
                         f"(distinct names, as the files spell them, none in both), got {classes!r} and "
                         f"{skip!r}; {first[1]}::{first[3]} has {_offers(_text(first))}")
    return _Labels(files, _header(files[0])[:2], classes, skip, radius, count_over)
