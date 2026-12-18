"""8-bit JPEG images of a Hugging Face repository, or the YOLO box tables that belong to them, chosen by a glob
over the repository's file listing and stacked along z, one image per plane.

The one url is the listing: the JSON document the Hugging Face API gives for a repository
(`https://huggingface.co/api/datasets/<owner>/<name>?blobs=true`), whose `siblings[].rfilename` name every file
of it. Hugging Face has no directory index (`.../resolve/main/<folder>/` answers 404), so no glob url can stand
for the files; the listing is fetched once, whole, and `params.glob` chooses the images from its paths. Each
path is resolved against the repository's file folder,
`https://huggingface.co/datasets/<owner>/<name>/resolve/<revision>/` (the revision the url names, `main` when it
names none), or against `params.base`.

An image keeps its samples: an RGB file is three `c` planes. With `params.boxes` and `params.classes` the array
is the label array of the same images instead: the table of the image `<folder>/images/<stem>.<ext>` is
`<folder>/labels/<stem>.txt` (the YOLO layout: the last `images` folder of the path becomes `labels`), a text
file with one row per box, `class x_center y_center width height`, the four numbers as fractions of the image
width and height. It becomes a label plane on that image's grid, read from the image's header, with every box
filled: by its 1-based row number (`boxes: instance`) or by its class id + 1 (`boxes: semantic`), painted as
jpeg-yolo-boxes-2 paints them. Raw and labels take the same url and the same glob, so their planes agree.

`open_array` reads the listing and the first image's header (and the first table); `read` gets the rest.
"""
import json
import math
import re
from fnmatch import fnmatchcase

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

BOX_MODES = ("instance", "semantic")
FRAMES = ("displayed", "stored")
# Exif orientation -> (swap, flip x, flip y): how a point (u, v) of the displayed picture, as fractions of its
# width and height, lies in the stored image: x = v if swap else u, y = u if swap else v, then 1 - x / 1 - y
TURNS = {1: (False, False, False), 2: (False, True, False), 3: (False, True, True), 4: (False, False, True),
         5: (True, False, False), 6: (True, False, True), 7: (True, True, True), 8: (True, True, False)}
UNTAGGED = (None, 0, 1)     # Exif orientations that turn nothing: no tag, 0 (not a defined value) and 1
EDGE = 1e-6                 # pixels: a box edge this close to a pixel boundary is on it (the fractions are rounded)
# JPEG start-of-frame markers: SOF0..SOF15 without DHT (C4), JPG (C8) and DAC (CC)
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
IMAGES, LABELS, TABLE_EXT = "images", "labels", ".txt"      # the YOLO layout: .../images/<stem>.jpg, .../labels/<stem>.txt
# the Hugging Face API's document for a dataset repository: host, repository id, revision
HF_API = re.compile(r"(https://[^/?#]+)/api/datasets/([^/?#]+(?:/[^/?#]+)?)(?:/revision/([^/?#]+))?/?(?:\?[^#]*)?")
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
GROUPS = 12                 # groups of files an error describes
TAKES = ("this snippet takes one url, the JSON file listing of a Hugging Face repository (its `siblings` name "
         "the files as `rfilename`), e.g. https://huggingface.co/api/datasets/<owner>/<name>?blobs=true, and "
         "chooses its images with params.glob")

Row = tuple[int, float, float, float, float]        # class id, x_center, y_center, width, height (fractions)
Path_ = tuple[str, ...]                             # a path of the listing, split at its `/`


# -- the listing

def _listed(io: IO, url: str) -> tuple[list[Path_], str]:
    """(the paths the listing names, sorted by folder and name; the commit it says it is of, for errors)."""
    data = io.fetch(url).read_bytes()
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError(f"{url} is not a JSON document (it starts {data[:24]!r}); {TAKES}") from None
    files = doc.get("siblings") if isinstance(doc, dict) else None
    if not isinstance(files, list):
        said = f"an object with the keys {sorted(doc)[:12]}" if isinstance(doc, dict) else type(doc).__name__
        raise ValueError(f"{url} is JSON without a `siblings` list ({said}); {TAKES}")
    names = [f.get("rfilename") if isinstance(f, dict) else None for f in files]
    if not names or not all(isinstance(n, str) and n for n in names):
        raise ValueError(f"{url}: `siblings` holds {len(names)} entries, and not every one names a file as "
                         f"`rfilename`; {TAKES}")
    paths = sorted({tuple(n.split("/")) for n in names})
    for p in paths:
        if any(s in ("", ".", "..") for s in p) or "::" in "/".join(p):
            raise ValueError(f"{url}: {'/'.join(p)!r} is not a relative path of a file; {TAKES}")
    sha = doc.get("sha")
    return paths, f"commit {sha}" if isinstance(sha, str) else "no stated commit"


def _escaped(name: str) -> str:
    """A name as an fnmatch pattern that matches it alone."""
    return "".join(f"[{ch}]" if ch in "*?[" else ch for ch in name)


def _offers(paths: list[Path_]) -> str:
    """What the listing names, as the globs that would choose it: its files grouped by their folder and by the
    ending of their name, each group with its count and its first file."""
    groups: dict[str, list[Path_]] = {}
    for p in paths:
        dot = p[-1].rfind(".")
        pattern = "/".join([*(_escaped(name) for name in p[:-1]), "*" + (_escaped(p[-1][dot:]) if dot > 0 else "")])
        groups.setdefault(pattern, []).append(p)
    said = [f"{pattern!r}: {len(members)} files, the first {'/'.join(members[0])!r}"
            for pattern, members in list(groups.items())[:GROUPS]]
    more = f"; and {len(groups) - GROUPS} more groups" if len(groups) > GROUPS else ""
    return (f"the listing names {len(paths)} files. By their folder and the ending of their name, as the glob "
            f"that chooses each group and the count it gives: {'; '.join(said)}{more}")


def _base(url: str, base: object) -> tuple[str, str]:
    """(the folder url the listing's paths are resolved against, how it was chosen)."""
    if base is not None:
        if (not isinstance(base, str) or not base.startswith(("http://", "https://")) or not base.endswith("/")
                or any(ch in base for ch in "?# ") or "::" in base):
            raise ValueError(f"params.base must be the url of a folder, http(s) and ending in /, that the "
                             f"listing's paths are below, got {base!r}")
        return base, "params.base"
    m = HF_API.fullmatch(url)
    if m is None:
        raise ValueError(f"params.base is needed: {url} is not a Hugging Face dataset listing "
                         "(https://<host>/api/datasets/<owner>/<name>[/revision/<revision>]), so nothing says "
                         "which folder its paths are below. Give that folder's url, ending in /; a Hugging Face "
                         "repository's is https://huggingface.co/[datasets/]<owner>/<name>/resolve/<revision>/")
    host, repo, revision = m.groups()
    return (f"{host}/datasets/{repo}/resolve/{revision or 'main'}/",
            "the repository's file folder at the revision the url names" if revision else
            "the repository's file folder at main, since the url names no revision")


def _quote(path: str) -> str:
    """A path of the listing as it stands in a url: every byte outside the unreserved set percent-encoded."""
    return "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode())


def _chosen(url: str, listed: list[Path_], commit: str, glob: str | None, count: int | None) -> list[Path_]:
    """The paths `glob` chooses from the listing, in plane order: by folder and name, as the listing sorts."""
    parts = [] if glob is None else glob.split("/")
    if glob is None or "" in parts:
        raise ValueError(f"params.glob {'is needed' if glob is None else f'{glob!r} has an empty segment'}: an "
                         "fnmatch pattern over the paths as the listing writes them, one segment per folder "
                         f"level (`*` stays inside a name). {url} ({commit}): {_offers(listed)}")
    found = [p for p in listed
             if len(p) == len(parts) and all(fnmatchcase(name, part) for name, part in zip(p, parts))]
    if not found:
        raise ValueError(f"no path of {url} ({commit}) matches params.glob {glob!r} (one segment per folder level, "
                         f"`*` stays inside a name, the paths as the listing writes them): {_offers(listed)}")
    if count is not None and count != len(found):
        raise ValueError(f"params.count is {count}, but params.glob {glob!r} matches {len(found)} files of {url} "
                         f"({commit}; first {'/'.join(found[0])!r}, last {'/'.join(found[-1])!r}); the "
                         "repository has changed, or the count is another glob's")
    if tables := [p for p in found if p[-1].lower().endswith(TABLE_EXT)]:
        raise ValueError(f"params.glob {glob!r} matches {len(tables)} {TABLE_EXT} files, e.g. "
                         f"{'/'.join(tables[0])!r}: the glob chooses the images, for a label array too, whose "
                         f"tables are found from them ({IMAGES}/<stem>.<ext> -> {LABELS}/<stem>{TABLE_EXT})")
    return found


def _table(image: Path_) -> Path_ | None:
    """The path of an image's box table: its last `images` folder as `labels`, its extension as `.txt`. None for
    an image that lies below no `images` folder."""
    at = max((i for i, name in enumerate(image[:-1]) if name == IMAGES), default=None)
    if at is None:
        return None
    return (*image[:at], LABELS, *image[at + 1:-1], (image[-1].rpartition(".")[0] or image[-1]) + TABLE_EXT)


def _tables(url: str, listed: list[Path_], images: list[Path_]) -> list[Path_]:
    """The table of each image, in the images' order. Every image must have one in the listing, so a table that
    went missing is not read as an image without boxes."""
    tables = [_table(p) for p in images]
    names = set(listed)
    if missing := [p for p, t in zip(images, tables) if t is None or t not in names]:
        folders = sorted({"/".join(p[:-1]) + "/" for p in listed if p[-1].lower().endswith(TABLE_EXT) and len(p) > 1})
        first, table = missing[0], _table(missing[0])
        wanted = (f"would be {'/'.join(table)!r}" if table is not None else
                  f"has no place, since the image lies below no `{IMAGES}` folder")
        raise ValueError(f"{len(missing)} of the {len(images)} images params.glob chooses have no box table in "
                         f"{url}: the table of {'/'.join(first)!r} {wanted} (the YOLO layout, <folder>/{IMAGES}/"
                         f"<stem>.<ext> -> <folder>/{LABELS}/<stem>{TABLE_EXT}). The listing's folders with "
                         f"{TABLE_EXT} files: {folders[:GROUPS] or 'none'}")
    return [t for t in tables if t is not None]


# -- the files

def _bytes(io: IO, url: str, resolved: str) -> bytes:
    """A file whole, staged by io.fetch: one request, and the label plane and the raw plane of one image share
    it. A 404 is said as what it is here, a path of the listing that the host does not have below the base."""
    try:
        return io.fetch(url).read_bytes()
    except Exception as e:
        if getattr(getattr(e, "response", None), "status_code", None) != 404:
            raise
        raise FileNotFoundError(f"{url}: 404 Not Found. The listing names this file and the host has none at "
                                f"that url. The listing's paths were resolved against {resolved}; if they are "
                                "below another folder or revision, give its url as params.base") from e


def _orientation(exif: bytes) -> int | None:
    """The Orientation tag (0x0112) of a TIFF-structured Exif block's first IFD, or None."""
    order = {b"II": "little", b"MM": "big"}.get(exif[:2])
    if order is None or len(exif) < 8:
        return None
    ifd = int.from_bytes(exif[4:8], order)
    for k in range(int.from_bytes(exif[ifd:ifd + 2], order)):
        entry = exif[ifd + 2 + 12 * k:ifd + 14 + 12 * k]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            return int.from_bytes(entry[8:10], order)
    return None


def _header(data: bytes, url: str) -> tuple[tuple[int, ...], int | None]:
    """((Y, X) or (Y, X, 3), Exif orientation or None) from a JPEG's segments before the scan; nothing is
    decoded."""
    if data[:3] != b"\xff\xd8\xff":
        raise ValueError(f"{url}: not a JPEG file: it starts {data[:8]!r}; this snippet reads JPEG images only, "
                         "so params.glob must choose them")
    pos, orientation = 2, None
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xFF:                              # a fill byte before the marker
            pos += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:    # markers without a length
            pos += 2
            continue
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if marker == 0xE1 and data[pos + 4:pos + 10] == b"Exif\x00\x00" and orientation is None:
            orientation = _orientation(data[pos + 10:pos + 2 + length])
        if marker in SOF and pos + 10 <= len(data):
            bits, ny, nx, ns = (data[pos + 4], int.from_bytes(data[pos + 5:pos + 7], "big"),
                                int.from_bytes(data[pos + 7:pos + 9], "big"), data[pos + 9])
            if bits != 8 or ns not in (1, 3):
                raise ValueError(f"{url}: a {bits}-bit JPEG with {ns} components; this snippet reads 8-bit grey "
                                 "or 3-component JPEGs only")
            return ((ny, nx) if ns == 1 else (ny, nx, ns)), orientation
        if marker == 0xDA:                              # start of scan: no frame header came before it
            break
        pos += 2 + length
    raise ValueError(f"{url}: no JPEG start-of-frame segment found")


def _rows(data: bytes, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; [] for an empty file (an image without boxes)."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not re.fullmatch(r"\d+", fields[0]):
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a YOLO box row 'class x_center y_center width "
                             "height' (a row with more numbers is a polygon, which this snippet does not read)")
        try:
            xc, yc, w, h = (float(f) for f in fields[1:])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a number") from None
        if not all(math.isfinite(v) for v in (xc, yc, w, h)):
            raise ValueError(f"{url} line {n}: {line[:80]!r} has a field that is not a finite number")
        rows.append((int(fields[0]), xc, yc, w, h))
    return rows


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], turn: tuple[bool, bool, bool],
           overhang: int, url: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (file order breaks ties).
    A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries. instance:
    1-based row number in the file; semantic: class id + 1. 0 is background. `turn` (TURNS) takes the boxes from
    the displayed picture to the stored image, whose shape `shape` is. A box may reach up to `overhang` pixels
    past the image and is clipped to it; further out, or with nothing left inside, it raises."""
    swap, flip_x, flip_y = turn
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        if cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class id {cls}, but params.classes {classes} names ids "
                             f"0..{len(classes) - 1} only")
        if swap:
            xc, yc, w, h = yc, xc, h, w
        xc, yc = 1 - xc if flip_x else xc, 1 - yc if flip_y else yc
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1) or over > overhang:
            raise ValueError(f"{url}: box {i + 1} (class {cls}) is empty or reaches outside the {nx}x{ny} image: "
                             f"stored pixels x {x0}..{x1}, y {y0}..{y1}"
                             + (f"; that is {over} px past the edge and params.overhang allows {overhang}"
                                if over > 0 else ""))
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} image altogether")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


class _Planes:
    """One image per z plane. Images: (Y, X) or (3, Y, X) per file, axes z[c]yx. Box tables: (Y, X), axes zyx."""

    def __init__(self, io: IO, images: list[str], tables: list[str] | None, resolved: str, boxes: str | None,
                 classes: list[str] | None, drawn_on: str | None, overhang: int):
        self._io, self._images, self._tables, self._resolved = io, images, tables, resolved
        self._boxes, self._classes, self._drawn_on, self._overhang = boxes, classes, drawn_on, overhang
        self._last: tuple[int, np.ndarray] | None = None    # the last decoded file: its c planes are read in turn
        self._file_shape = _header(self._get(images[0]), images[0])[0]     # every image must have this shape
        if tables is not None:
            _rows(self._get(tables[0]), tables[0])          # a first file that is not a box table fails at open
        c = () if tables is not None else self._file_shape[2:]     # () or (3,)
        self.axes = "z" + ("c" if c else "") + "yx"
        self.shape: tuple[int, ...] = (len(images),) + c + self._file_shape[:2]
        self.dtype = np.dtype("uint8" if tables is None else "uint16")
        self.access = "plane"           # a y/x region costs its file: one JPEG, decoded whole
        self.voxel_size_nm = None       # a JPEG's density describes print size, and a box table has none

    def _get(self, url: str) -> bytes:
        return _bytes(self._io, url, self._resolved)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._file(k)[inner] for k in range(len(self._images))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self.shape[1:], bool)[inner].shape,
                                                            self.dtype)
        return self._file(range(len(self._images))[z])[inner]   # IndexError when out of range, like numpy

    def _file(self, k: int) -> np.ndarray:
        """Plane k as (Y, X) or (3, Y, X), its image checked against the array's shape."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image = self._images[k]
        data = self._get(image)
        shape, orientation = _header(data, image)           # refused before decoding when it is another shape
        if shape != self._file_shape:
            raise ValueError(f"{image}: {shape}, not the first image's {self._file_shape} ({self._images[0]}); "
                             "all images of one array must agree, so choose each shape with a glob of its own")
        if self._tables is None:
            a = np.asarray(imagecodecs.jpeg_decode(data))
            if a.shape != shape or a.dtype != self.dtype:
                raise ValueError(f"{image}: decoded as {a.dtype} {a.shape}, its header says {shape}")
            a = np.moveaxis(a, 2, 0) if a.ndim == 3 else a
        else:
            table = self._tables[k]
            rows = _rows(self._get(table), table)
            turned = orientation not in UNTAGGED
            if rows and turned and self._drawn_on is None:
                raise ValueError(f"{table}: {image} has Exif orientation {orientation}, so its stored pixels are "
                                 "turned against the picture a viewer shows; set params.drawn_on to say which of "
                                 f"the two the box fractions are of ({' or '.join(FRAMES)})")
            if rows and turned and self._drawn_on == "displayed" and orientation not in TURNS:
                raise ValueError(f"{image}: Exif orientation {orientation} is not one of 0..8")
            turn = TURNS[orientation if turned and self._drawn_on == "displayed" else 1]
            a = _paint(shape[:2], rows, self._boxes, self._classes, turn, self._overhang, table)
        self._last = (k, a)
        return a


def open_array(src: Source, io: IO) -> Array:
    glob, count, base = (src.params.get(k) for k in ("glob", "count", "base"))
    boxes, classes = src.params.get("boxes"), src.params.get("classes")
    drawn_on, overhang = src.params.get("drawn_on"), src.params.get("overhang")
    if glob is not None and not isinstance(glob, str):
        raise ValueError(f"params.glob must be a string, got {glob!r}")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a positive integer, the number of images params.glob chooses, "
                         f"got {count!r}")
    if boxes is not None and boxes not in BOX_MODES:
        raise ValueError(f"params.boxes must be one of {BOX_MODES}, got {boxes!r}")
    if classes is not None and not (isinstance(classes, list) and classes and len(set(classes)) == len(classes)
                                    and all(isinstance(c, str) and c for c in classes)):
        raise ValueError(f"params.classes must be a list of distinct class names, got {classes!r}")
    if drawn_on is not None and drawn_on not in FRAMES:
        raise ValueError(f"params.drawn_on must be one of {FRAMES}, got {drawn_on!r}")
    if overhang is not None and (isinstance(overhang, bool) or not isinstance(overhang, int) or overhang < 0):
        raise ValueError(f"params.overhang must be a whole number of pixels from 0, got {overhang!r}")
    label = boxes is not None or classes is not None
    if label and (boxes is None or classes is None):
        raise ValueError(f"a label array needs both params.boxes ({' or '.join(BOX_MODES)}) and params.classes "
                         "(the class names, in class id order from 0); a raw array takes neither")
    if not label and (drawn_on is not None or overhang is not None):
        raise ValueError("params.drawn_on and params.overhang apply to a label array, which params.boxes and "
                         "params.classes make of the images' box tables")
    if len(src.urls) != 1:
        raise ValueError(f"{len(src.urls)} urls: {TAKES}")
    url = src.urls[0]
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url} is a glob url or a folder; {TAKES}. No directory index is read")
    root, why = _base(url, base)
    listed, commit = _listed(io, url)
    images = _chosen(url, listed, commit, glob, count)
    tables = _tables(url, listed, images) if label else None
    return _Planes(io, [root + _quote("/".join(p)) for p in images],
                   None if tables is None else [root + _quote("/".join(p)) for p in tables],
                   f"{root} ({why})", boxes, classes, drawn_on, overhang or 0)
