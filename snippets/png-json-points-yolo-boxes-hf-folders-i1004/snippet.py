"""8-bit PNG images that a Hugging Face dataset repository holds one file each, chosen by a glob over the
repository's file paths (or named by plain urls), stacked along z, one image per plane; or the annotations
written for them, one file per image in another folder under the same file name stem, on the same planes:

- class points (`<stem>.json`): one JSON object per image whose keys are class names, each holding a list of
  `[x, y]` points in pixels of the image, `{"pseudothecia": [[419, 241], ...], "stoma": [[470, 312], ...],
  "Human Annotated": true}`. A key that holds no list is not a class and is not read. The pixel that holds a
  point is the 1-based position of its key in `params.classes`, every other pixel 0 (a points table, not masks);
- YOLO box tables (`<stem>.txt`): rows `class x_center y_center width height`, the four numbers as fractions of
  the image, each box filled with its class id + 1 (`boxes: semantic`) or its 1-based row number (`instance`).

huggingface.co serves no directory index, so no glob url can name the files of one of its folders. The url of
an array is the repository's file list instead, a JSON document of the Hub's API that names every file of the
repository at a revision in one request,
`https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings`, and the files
are chosen from it by `params.images` and, for a label, `params.annotations`, globs over the repository paths.
Each chosen file is then read from `<host>/datasets/<owner>/<name>/resolve/<revision>/<path>`.

A label array names the images of its raw (the same `params.images`, or the same image urls in the same order)
and the annotation files: z follows the images, so plane k of a label is the annotation of image k of its raw.

Every file is a request of its own, so nothing is read before it is needed. `open_array` reads the file list,
the first image's header (the grid of every plane) and, for a label, the first annotation file; a plane reads its
own image (a raw) or its own annotation file and its image's header (a label).
"""
import json
import math
import re
from collections import Counter
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
POINTS_EXT, BOXES_EXT = ".json", ".txt"     # a url whose file name ends so is an annotation file, any other an image
LISTING = re.compile(r"(https?://[^/?#]+)/api/datasets/([^/?#]+/[^/?#]+)/revision/([^/?#]+)(\?[^#]*)?")
LISTING_FORM = "https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings"
UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 33               # a PNG's signature (8 bytes) and its IHDR chunk
KINDS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}     # IHDR colour types
SHOWN = 5               # files an error names before its list is cut
SURVEY = 25             # annotation files an error about params.classes reads to say which classes they hold
ID_MAX = 65535          # the labels are uint16
EDGE = 1e-6             # pixels: a box edge this close to a pixel boundary is on it (the fractions are decimals)

Head = tuple[int, int, int]                         # Y, X, samples (1 grey, 3 RGB)
Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Point = tuple[int, float, float]                    # class id from 1, x, y (pixels of the image)


def _cut(items: list[str], shown: int = SHOWN) -> str:
    return ", ".join(items[:shown]) + (f", ... ({len(items)} in all)" if len(items) > shown else "")


def _name(url: str) -> str:
    return url.rpartition("/")[2]


def _stem(url: str) -> str:
    """A file's name without its folders and extension: what pairs an annotation file with its image."""
    return _name(url).rpartition(".")[0] or _name(url)


def _ext(url: str) -> str:
    return "." + _name(url).rpartition(".")[2].lower() if "." in _name(url) else ""


def _quote(path: str) -> str:
    """A repository path as the path of a url: every byte but letters, digits, `-._~` and `/` percent-encoded."""
    return "".join(ch if ch in UNRESERVED else "".join(f"%{b:02X}" for b in ch.encode()) for ch in path)


# -- the repository's file list


def _listing(io: IO, url: str) -> list[str]:
    """The path of every file of the repository at the revision, from the Hub's API in one request."""
    try:
        doc = json.loads(io.fetch(url).read_bytes().decode("utf-8"))
        return [str(s["rfilename"]) for s in doc["siblings"]]
    except (ValueError, KeyError, TypeError) as e:      # no JSON, or not the object the API documents
        raise ValueError(f"{url}: not a Hugging Face repository file list (a JSON object with `siblings`, each "
                         f"with an `rfilename`; the url is {LISTING_FORM}): {type(e).__name__}: {e}") from None


def _offers(paths: list[str]) -> str:
    """The folders of the repository with the files each holds, counted by extension: what a glob chooses from."""
    dirs: dict[str, Counter] = {}
    for p in paths:
        dirs.setdefault(p.rpartition("/")[0] + "/" if "/" in p else "(the root)", Counter())[_ext(p) or "(none)"] += 1
    return _cut([f"{d} ({', '.join(f'{n} {e}' for e, n in sorted(k.items()))})" for d, k in sorted(dirs.items())], 40)


def _chosen(paths: list[str], glob: object, what: str, url: str) -> list[str]:
    """The repository paths that match one glob param, sorted (fnmatch syntax, case-sensitive; `*` also crosses
    `/`, as it does over a zip's members)."""
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.{what} must be a glob over the repository's file paths, e.g. "
                         f"<folder>/*{'.png' if what == 'images' else POINTS_EXT}, got {glob!r}. The folders of "
                         f"{url} and their files: {_offers(paths)}")
    found = sorted(p for p in paths if fnmatchcase(p, glob))
    if not found:
        raise ValueError(f"params.{what} {glob!r} matches none of the {len(paths)} files of {url}. Its folders and "
                         f"their files: {_offers(paths)}")
    return found


def _files(src: Source, io: IO) -> tuple[list[str], list[str]]:
    """(image urls, annotation file urls) of the array. Its url is either one repository file list, from which
    params.images and params.annotations choose (each sorted by path), or plain file urls in binding order, of
    which those ending .json or .txt are annotation files."""
    globs = {k: src.params[k] for k in ("images", "annotations") if k in src.params}
    lists = [u for u in src.urls if LISTING.fullmatch(u)]
    if not lists:
        if globs:
            raise ValueError(f"params {sorted(globs)} choose files from a repository's file list, but no url is "
                             f"one ({LISTING_FORM}); with plain file urls, leave them out")
        if len(set(src.urls)) != len(src.urls):
            twice = sorted(u for u, n in Counter(src.urls).items() if n > 1)
            raise ValueError(f"the urls name the same file twice: {_cut(twice)}")
        return ([u for u in src.urls if _ext(u) not in (POINTS_EXT, BOXES_EXT)],
                [u for u in src.urls if _ext(u) in (POINTS_EXT, BOXES_EXT)])
    if len(src.urls) != 1:
        raise ValueError(f"a repository file list ({lists[0]}) is the one url of its array: its files are chosen "
                         f"by params.images and params.annotations, not by further urls ({len(src.urls)} given)")
    url = lists[0]
    m = LISTING.fullmatch(url)
    paths = _listing(io, url)
    if "images" not in globs:
        raise ValueError("params.images is needed with a repository file list: a glob over the paths of the "
                         f"images, e.g. <folder>/*.png. The folders of {url} and their files: {_offers(paths)}")
    images = _chosen(paths, globs["images"], "images", url)
    notes = _chosen(paths, globs["annotations"], "annotations", url) if "annotations" in globs else []
    if wrong := [p for p in images if _ext(p) in (POINTS_EXT, BOXES_EXT)]:
        raise ValueError(f"params.images {globs['images']!r} matches {len(wrong)} annotation file(s) "
                         f"({_cut(wrong, 3)}): it names the images, params.annotations their annotation files")
    if wrong := [p for p in notes if _ext(p) not in (POINTS_EXT, BOXES_EXT)]:
        raise ValueError(f"params.annotations {globs['annotations']!r} matches {len(wrong)} file(s) that are "
                         f"neither {POINTS_EXT} point files nor {BOXES_EXT} box tables ({_cut(wrong, 3)}): narrow it")
    return tuple([f"{m[1]}/datasets/{m[2]}/resolve/{m[3]}/{_quote(p)}" for p in chosen] for chosen in (images, notes))


# -- images


def _head(io: IO, url: str) -> Head:
    """(Y, X, samples) of the image at `url` from its IHDR chunk, the first 33 bytes of the PNG; nothing is
    decoded. The file is fetched whole: it is the file its raw plane reads, which a job that reads both planes
    then has, and a range of it would cost the server as many requests."""
    with open(io.fetch(url), "rb") as fh:
        data = fh.read(HEAD)
    if data[:8] != PNG:
        raise ValueError(f"{url} is not a PNG file: "
                         + (f"it starts {data[:8]!r}" if data else "it is empty (0 bytes)")
                         + f"; the urls must name 8-bit PNG images (and, for a label array, {POINTS_EXT} point "
                         f"files or {BOXES_EXT} box tables)")
    if len(data) < HEAD or data[12:16] != b"IHDR":
        raise ValueError(f"{url}: a PNG that does not start with an IHDR chunk")
    nx, ny, bits, kind = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"), data[24], data[25]
    if bits != 8 or kind not in (0, 2) or not (ny and nx):
        raise ValueError(f"{url}: a PNG of {bits} bits a sample, {KINDS.get(kind, f'colour type {kind}')}, "
                         f"{ny}x{nx} (Y x X); this snippet reads 8-bit grey and 8-bit RGB PNGs (no alpha, palette "
                         "or 16-bit)")
    return ny, nx, 3 if kind == 2 else 1


# -- class points


def _classes_of(doc: object, url: str) -> dict[str, list]:
    """The class keys of one point file with their lists: every key of the object that holds a list. A key that
    holds anything else (`"Human Annotated": true`) says something about the file, not where an object is."""
    if not isinstance(doc, dict):
        raise ValueError(f"{url}: the JSON is a {type(doc).__name__}, not an object with one key per class, each "
                         "holding a list of [x, y] points")
    return {k: v for k, v in doc.items() if isinstance(v, list)}


def _doc(data: bytes, url: str) -> object:
    try:
        return json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None


def _points(data: bytes, classes: list[str], ny: int, nx: int, url: str) -> list[Point]:
    """The points of one file, class by class in the order of `classes`, each class in file order. Every class
    key of the file must be listed, and every point must lie on the image."""
    held = _classes_of(_doc(data, url), url)
    if unknown := [k for k in held if k not in classes]:
        raise ValueError(f"{url}: its class key(s) {unknown} are not in params.classes {classes}. The file holds "
                         f"{_keys(Counter({k: len(v) for k, v in held.items()}))}; every key that holds a list "
                         "is a class and must be listed, so no annotation is left out unseen")
    out: list[Point] = []
    for class_id, name in enumerate(classes, 1):
        for n, p in enumerate(held.get(name, [])):      # a class the file does not mention has no points in it
            if not (isinstance(p, list) and len(p) == 2
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)):
                raise ValueError(f"{url}: {name}[{n}] is {str(p)[:80]}, not a point [x, y] of two numbers")
            x, y = float(p[0]), float(p[1])
            if not (0 <= x < nx and 0 <= y < ny):       # NaN fails here too
                raise ValueError(f"{url}: {name}[{n}] is {p}, not on its image of {ny}x{nx} (Y x X): x must be "
                                 f"in 0..{nx} and y in 0..{ny}, below the upper end. The points are pixels of "
                                 "the image, and a point off it is not moved onto it")
            out.append((class_id, x, y))
    return out


def _mark(points: list[Point], ny: int, nx: int, radius: int) -> np.ndarray:
    """A (Y, X) plane of class ids: a point (x, y) marks pixel (floor(y), floor(x)), where pixel (i, j) covers x
    in [j, j + 1) and y in [i, i + 1). With a radius every pixel whose centre is within it of a point's pixel is
    marked too, a pixel in reach of several points taking the nearest. Two points in one pixel: the later one in
    the order of params.classes, then of the file, is kept."""
    out = np.zeros((ny, nx), np.uint16)
    if not points:
        return out
    ids = np.array([p[0] for p in points], np.uint16)
    xs = np.floor(np.array([p[1] for p in points])).astype(np.int64)
    ys = np.floor(np.array([p[2] for p in points])).astype(np.int64)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = ys + dy, xs + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


def _keys(counts: Counter) -> str:
    return _cut([f"{k!r} ({n} points)" for k, n in counts.items()], 40) if counts else "no class key"


# -- box tables


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order (blank lines are not rows); [] for an empty file (an image
    without boxes). Every row is checked: five fields, a whole class id, a centre on the image and a width and a
    height that are fractions of it and not 0."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table") from None
    rows: list[Row] = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             f"height' ({len(fields)} fields; a row with more numbers is a polygon or an oriented "
                             "box, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(v) for v in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not (0 <= xc <= 1 and 0 <= yc <= 1 and 0 <= w <= 1 and 0 <= h <= 1):     # NaN and inf fail here too
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a box in fractions of its image: the centre "
                             "must lie in 0..1 and width and height in 0..1. Numbers above 1 are pixels, which "
                             "this snippet does not read, and a box whose centre is off the image is not clipped "
                             "to it")
        if w == 0 or h == 0:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is a box without area (a width or a height of 0): "
                             "it covers no pixel, and this snippet leaves no row out unsaid")
        rows.append((int(fields[0]), xc, yc, w, h))
    if len(rows) > ID_MAX:
        raise ValueError(f"{url}: {len(rows)} boxes do not fit uint16 ids")
    return rows


def _paint(rows: list[Row], ny: int, nx: int, semantic: bool) -> np.ndarray:
    """The boxes of one table on a plane `ny` high and `nx` wide. A box covers every pixel it touches: its edges
    `(centre -+ size / 2) * image size` are moved outwards to pixel boundaries, then clipped to the image (the
    centre is on the image, so at least one pixel is left). The boxes are painted largest first, so the smaller
    of two that overlap is on top (file order breaks ties). instance: the 1-based row number in the table;
    semantic: class id + 1. 0 is background."""
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows, 1):
        x0, x1 = max(math.floor((xc - w / 2) * nx + EDGE), 0), min(math.ceil((xc + w / 2) * nx - EDGE), nx)
        y0, y1 = max(math.floor((yc - h / 2) * ny + EDGE), 0), min(math.ceil((yc + h / 2) * ny - EDGE), ny)
        boxes.append((-(x1 - x0) * (y1 - y0), i, x0, y0, x1, y1, cls))
    out = np.zeros((ny, nx), np.uint16)
    for _, i, x0, y0, x1, y1, cls in sorted(boxes):
        out[y0:y1, x0:x1] = cls + 1 if semantic else i
    return out


def _ids(counts: Counter) -> str:
    return _cut([f"{i} ({n} boxes)" for i, n in sorted(counts.items())], 40)


# -- what an array's annotation files hold, for an error about params.classes


def _held(io: IO, files: list[str], points: bool) -> str:
    """Which classes the array's annotation files hold and how often. Each file is a request of its own, so at
    most SURVEY of them are read, evenly spaced through the array."""
    step = max(1, math.ceil(len(files) / SURVEY))
    read = files[::step]
    which = f"the {len(files)} file(s) of this array" if step == 1 else (
        f"{len(read)} of the {len(files)} files of this array (every {step}th in the images' order; the others "
        "were not read)")
    counts: Counter = Counter()
    if not points:
        counts.update(row[0] for url in read for row in _rows(io.fetch(url).read_bytes(), url))
        return f"{which} hold no box" if not counts else f"{which} hold the class ids {_ids(counts)}"
    other: Counter = Counter()
    for url in read:
        doc = _doc(io.fetch(url).read_bytes(), url)
        held = _classes_of(doc, url)
        for k, v in held.items():
            counts[k] += len(v)
        other.update(k for k in doc if k not in held)
    skipped = f"; their keys that hold no list, and are not read: {sorted(other)}" if other else ""
    return f"{which} hold the class keys {_keys(counts)}{skipped}"


class _Stack:
    """One image per z plane. Images: zyx (grey) or zcyx (RGB, c = R, G, B), uint8. Labels: zyx, uint16.
    `files` is None for the images, else one annotation file per image; `kind` says what they are."""

    def __init__(self, io: IO, images: list[str], files: list[str] | None, kind: str, classes: list[str] | None,
                 radius: int) -> None:
        self._io, self._images, self._files, self._kind = io, images, files, kind
        self._classes, self._radius = classes, radius
        first = _head(io, images[0])
        self._yx, self._samples = first[:2], first[2]
        self._heads: dict[int, Head] = {0: first}
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        colour = files is None and first[2] == 3
        self.axes = "z" + ("c" if colour else "") + "yx"
        self.shape = (len(images),) + ((3,) if colour else ()) + self._yx
        self.dtype = np.dtype("uint8" if files is None else "uint16")
        self.voxel_size_nm = None       # the annotations carry none, and a PNG's pHYs chunk is a print density
        self.access = "plane"           # one file per plane: any y/x region costs that whole file
        if files is not None:
            self._last = (0, self._label(0))    # a first file that is no such annotation file fails at open

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._images))[z])[inner].copy()   # IndexError out of range, like numpy
        planes = [self._plane(k)[inner] for k in range(len(self._images))[z]]
        if planes:
            return np.stack(planes)
        return np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape, self.dtype)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k) if self._files is None else self._label(k))
        return self._last[1]

    def _measured(self, k: int) -> Head:
        """Image k's (Y, X, samples) from its header, held against the first image's, which is the array's."""
        url = self._images[k]
        if k not in self._heads:
            self._heads[k] = _head(self._io, url)
        ny, nx, samples = self._heads[k]
        if (ny, nx) != self._yx:
            raise ValueError(f"{url} is {ny}x{nx} (Y x X) and the first image of the array ({self._images[0]}) "
                             f"{self._yx[0]}x{self._yx[1]}: this snippet reads images of one shape, and nothing "
                             "is padded or cropped. Narrow the urls to the images of one shape")
        if self._files is None and samples != self._samples:
            raise ValueError(f"{url} has {samples} sample(s) a pixel and the first image of the array "
                             f"({self._images[0]}) {self._samples}: an array holds grey or RGB images, not both. "
                             "Narrow the urls to one kind")
        return ny, nx, samples

    def _decoded(self, k: int) -> np.ndarray:
        """Image k as (Y, X) or (3, Y, X), decoded whole: a PNG's rows are one deflate stream, each filtered
        against the row above."""
        ny, nx, samples = self._measured(k)
        url = self._images[k]
        a = np.asarray(imagecodecs.png_decode(self._io.fetch(url).read_bytes()))
        want = (ny, nx) + ((3,) if samples == 3 else ())
        if a.dtype != np.uint8 or a.shape != want:      # a tRNS chunk gives the decoded image an alpha sample
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, its header says uint8 {want}; this snippet "
                             "reads PNGs without transparency only")
        return np.moveaxis(a, 2, 0) if a.ndim == 3 else a

    def _label(self, k: int) -> np.ndarray:
        """The annotation file of image k on its plane. The image's own header is read (the image is not
        decoded): its shape must be the array's, the first image's."""
        ny, nx, _ = self._measured(k)
        url = self._files[k]
        data = self._io.fetch(url).read_bytes()
        if self._kind == "points":
            return _mark(_points(data, self._classes, ny, nx, url), ny, nx, self._radius)
        rows = _rows(data, url)
        if self._classes is not None and any(row[0] >= len(self._classes) for row in rows):
            raise ValueError(f"{url} holds the class ids {_ids(Counter(row[0] for row in rows))}, but "
                             f"params.classes names {len(self._classes)} class(es), ids 0..{len(self._classes) - 1}"
                             "; params.classes is the class names in id order from 0, one for every id the tables "
                             "hold")
        return _paint(rows, ny, nx, self._kind == "semantic")


def _pair(images: list[str], files: list[str]) -> list[str]:
    """The annotation file of each image, in the images' order, found by file name stem. Every image must have
    one file and every file an image, so a file that went missing is not passed over."""
    by_stem: dict[str, str] = {}
    for url in files:
        if by_stem.setdefault(_stem(url), url) != url:
            raise ValueError(f"{url} and {by_stem[_stem(url)]} are two annotation files with one file name stem, "
                             "so neither can be paired with an image by it: narrow their urls to one folder")
    stems = [_stem(url) for url in images]
    if twice := sorted(s for s, n in Counter(stems).items() if n > 1):
        raise ValueError(f"several images have the same file name stem, so an annotation file cannot be paired by "
                         f"it: {_cut(twice)}")
    if extra := sorted(set(by_stem) - set(stems)):
        raise ValueError(f"{len(extra)} of the {len(files)} annotation file(s) have no image of the same file "
                         f"name stem in the array: {_cut([by_stem[s] for s in extra])}. A label array names the "
                         "images of its raw and the annotation files of those images")
    if missing := [url for url, s in zip(images, stems) if s not in by_stem]:
        raise ValueError(f"{len(missing)} of the {len(images)} image(s) have no annotation file of the same file "
                         f"name stem in the array: {_cut(missing)}. An image without objects has a file without "
                         "points or rows; this snippet does not take a missing one for it")
    return [by_stem[s] for s in stems]


def open_array(src: Source, io: IO) -> Array:
    mode, classes, count, radius = (src.params.get(k) for k in ("boxes", "classes", "count", "radius"))
    if mode is not None and mode not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES} (for an array of {BOXES_EXT} box tables; none "
                         f"for the images or for {POINTS_EXT} point files), got {mode!r}")
    if classes is not None and not (isinstance(classes, list) and 1 <= len(classes) <= ID_MAX
                                    and len(set(map(str, classes))) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names in id order, got {classes!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be the number of images, a whole number above 0, got {count!r}")
    if radius is not None and (isinstance(radius, bool) or not isinstance(radius, int) or radius < 0):
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    images, notes = _files(src, io)
    points = [u for u in notes if _ext(u) == POINTS_EXT]
    tables = [u for u in notes if _ext(u) == BOXES_EXT]
    if not images:
        raise ValueError(f"the urls name no image, only {len(notes)} annotation file(s): a label array names the "
                         "images of its raw, in the raw's order, and their annotation files (the annotations are "
                         "on the image's grid, which its header gives)")
    if count is not None and count != len(images):
        raise ValueError(f"params.count is {count}, but the array has {len(images)} images")
    if points and tables:
        raise ValueError(f"the array has {len(points)} {POINTS_EXT} point file(s) and {len(tables)} {BOXES_EXT} box "
                         "table(s): a label array is one or the other, so bind two labels")
    if not notes:
        if extra := sorted(set(src.params) - {"count", "images"}):
            raise ValueError(f"params {extra} belong to a label array, but the array has no annotation file: name "
                             f"the {POINTS_EXT} point files or the {BOXES_EXT} box tables (params.annotations with "
                             "a repository file list, else their urls), or leave these params out for the images")
        return _Stack(io, images, None, "images", None, 0)
    if points:
        if mode is not None:
            raise ValueError(f"params.boxes belongs to {BOXES_EXT} box tables; the array's annotation files are "
                             f"{POINTS_EXT} point files, whose points are always marked with their class "
                             "(params.classes)")
        paired = _pair(images, points)
        if classes is None:
            raise ValueError(f"an array of {POINTS_EXT} point files needs params.classes: the class keys of the "
                             "files in id order (a point's pixel holds the 1-based position of its key in the "
                             f"list); {_held(io, paired, True)}")
        return _Stack(io, images, paired, "points", classes, radius or 0)
    if radius is not None:
        raise ValueError(f"params.radius belongs to {POINTS_EXT} point files; the array's annotation files are "
                         f"{BOXES_EXT} box tables")
    if mode is None:
        raise ValueError(f"the array has {len(tables)} {BOXES_EXT} box table(s): set params.boxes to say how their "
                         "boxes are painted, 'instance' (each box its 1-based row number in its table; no class "
                         "names needed) or 'semantic' (each box its class id + 1; needs params.classes)")
    if classes is not None and mode != "semantic":
        raise ValueError("params.classes belongs to boxes: semantic, whose values it names; leave it out for "
                         "boxes: instance, which needs no class names")
    paired = _pair(images, tables)
    if mode == "semantic" and classes is None:
        raise ValueError("params.boxes 'semantic' needs params.classes: the class names in class id order, the "
                         "first is id 0 (a value is its class id + 1). The tables hold ids only; "
                         f"{_held(io, paired, False)}. boxes: instance needs no class names")
    return _Stack(io, images, paired, mode, classes, 0)
