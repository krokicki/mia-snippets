"""Grey PNG frames named by a BioStudies JSON file list, one per z plane, or their YOLO box tables as a label.

The url is the `.json` form of a submission's file list: one array of `{"path", "size", "attributes": [{"name",
"value"}]}`, a file per entry, the path taken below the submission's files folder. `params.files` is an fnmatch
pattern over `path`; the entries it matches are the planes, in natural name order (`_t2` before `_t10`). No
folder is listed: the list is the only index the host has.

- Without `params.boxes` the array is the frames: PNG, one grey sample of 8 or 16 bits, values as stored (zyx).
- With `params.boxes` it is a label on the same planes. The urls are then two lists, the image list and the
  annotation list, whose entries are box tables that each name their frame in the attribute `source_image`. The
  table of a frame is painted on the frame's grid (rows `class x_center y_center width height`, fractions of the
  frame); a frame that no entry of the annotation list names is an all-background plane.

`open_array` reads the lists, the first frame and, for a label, the first table. `read` fetches the files of
the planes it is asked for, each whole. A fetch that fails in transit (a timeout, a cut connection, a proxy's
502, a 5xx or 429) is tried again, 8 times over three minutes.
"""
import json
import math
import re
import struct
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
MODES = ("instance", "semantic")
SOURCE = "source_image"         # the attribute by which an annotation list's entry names its image
PIXEL_UM = {"y": "pixel_size_y_um", "x": "pixel_size_x_um"}     # attributes of an image entry, micrometres
SIZE = ("height", "width")      # attributes of an image entry, pixels
EDGE = 1e-6         # px: a box edge this near a pixel boundary is on it (the tables' numbers are written in full)
NAMED = 3           # names an error shows of a group
FOLDERS = 40        # folders an error lists
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a fetch that failed in transit
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
BIOSTUDIES = re.compile(r"https?://[^/]+/biostudies/files/[^/]+/")

Row = tuple[int, float, float, float, float]       # class id, x centre, y centre, width, height


class _Entry(NamedTuple):
    path: str
    attributes: dict[str, str]      # the attributes that have a value


class _List(NamedTuple):
    url: str
    entries: list[_Entry]


class TransitFailure(RuntimeError):
    """A fetch that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _fetch(io: IO, url: str) -> Path:
    """`io.fetch(url)`, tried again after each of WAITS while it fails in transit; any other error (a 404, the
    byte cap, a host that is not allowed) is raised at once. `io` tries a request four times in 21 s itself;
    the EBI hosts, through a proxy, have answered 502 for longer than that."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return io.fetch(url)
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _few(values: list[str]) -> str:
    return ", ".join(repr(v) for v in values[:NAMED]) + (", ..." if len(values) > NAMED else "")


def _natural(path: str) -> list[tuple[int, int, str]]:
    """Sort key: runs of digits compare by their value, everything else as text."""
    return [(0, int(s), s) if s.isdigit() else (1, 0, s) for s in re.split(r"(\d+)", path) if s]


def _list(io: IO, url: str) -> _List:
    """The entries of a JSON file list, in the list's order."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of a BioStudies JSON file list (a plain file), not a "
                         "glob, a zip member or a folder")
    data = _fetch(io, url).read_bytes()
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ValueError(f"{url} is not JSON ({str(e)[:80]}; it starts {data[:40]!r}). This snippet reads the "
                         ".json form of a BioStudies file list, not the .tsv beside it") from None
    if not isinstance(doc, list) or not doc:
        raise ValueError(f"{url}: a file list is a JSON array of {{path, size, attributes}} objects with at least "
                         f"one entry, got {type(doc).__name__} {str(doc)[:120]!r}")
    entries, seen = [], set()
    for n, e in enumerate(doc):
        path, attributes = (e.get("path"), e.get("attributes", [])) if isinstance(e, dict) else (None, None)
        parts = path.split("/") if isinstance(path, str) else [""]
        if any(s in ("", ".", "..") for s in parts) or ":" in parts[0] or "::" in path:
            raise ValueError(f"{url}: entry {n} has no usable \"path\" (a file's path below the submission's files "
                             f"folder): {str(e)[:200]!r}")
        if not isinstance(attributes, list) or not all(isinstance(a, dict) and isinstance(a.get("name"), str)
                                                       for a in attributes):
            raise ValueError(f"{url}: the \"attributes\" of entry {n} ({path!r}) are not a list of "
                             f"{{name, value}} objects: {str(attributes)[:200]!r}")
        if path in seen:
            raise ValueError(f"{url} names {path!r} twice, and a file is one plane")
        seen.add(path)
        entries.append(_Entry(path, {a["name"]: str(a["value"]) for a in attributes if a.get("value") is not None}))
    return _List(url, entries)


def _offers(entries: list[_Entry]) -> str:
    """The folders of a list's files, each with its number of files by ending and its first and last name."""
    folders: dict[str, list[str]] = {}
    for e in entries:
        folder, _, name = e.path.rpartition("/")
        folders.setdefault(folder + "/" if folder else "", []).append(name)
    said = []
    for folder, names in list(folders.items())[:FOLDERS]:
        endings: dict[str, int] = {}
        for name in names:
            ending = "." + name.rpartition(".")[2] if "." in name else "no ending"
            endings[ending] = endings.get(ending, 0) + 1
        names = sorted(names, key=_natural)
        said.append(f"{folder or '(top)'} ({', '.join(f'{v} {k}' for k, v in endings.items())}: "
                    + (f"{names[0]!r} to {names[-1]!r}" if len(names) > 1 else repr(names[0])) + ")")
    return "; ".join(said) + (f"; and {len(folders) - FOLDERS} more folders" if len(folders) > FOLDERS else "")


def _chosen(image_list: _List, pattern: object) -> list[_Entry]:
    """The entries whose path matches params.files, in natural name order."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("params.files is needed: an fnmatch pattern (case-sensitive, `*` also crosses `/`) over the "
                         f"paths of {image_list.url}, e.g. '<folder>/*.png' for the frames of one folder. The list "
                         f"names {len(image_list.entries)} files: {_offers(image_list.entries)}")
    chosen = [e for e in image_list.entries if fnmatchcase(e.path, pattern)]
    if not chosen:
        raise ValueError(f"params.files {pattern!r} matches no path of {image_list.url} (fnmatch, case-sensitive, "
                         f"`*` also crosses `/`), which names {len(image_list.entries)} files: "
                         f"{_offers(image_list.entries)}")
    return sorted(chosen, key=lambda e: _natural(e.path))


def _root(url: str, root: object) -> str:
    """The folder the list's paths lie below: params.root, else the submission's files folder as the url of
    the list names it (.../Files/ on the FTP tree, .../biostudies/files/<accession>/ on the files service)."""
    if root is not None:
        if not isinstance(root, str) or "://" not in root or not root.endswith("/") or "::" in root:
            raise ValueError(f"params.root must be the url of a folder, ending in /, got {root!r}")
        return root
    at = url.rfind("/Files/")
    if at >= 0:
        return url[:at + len("/Files/")]
    service = BIOSTUDIES.match(url)
    if service:
        return service.group(0)
    raise ValueError(f"params.root is needed: the url of the folder, ending in /, below which the paths of {url} "
                     "lie. It is only known without it for a list below .../Files/ or "
                     ".../biostudies/files/<accession>/")


def _url(root: str, path: str) -> str:
    """The url of the file a list's path names: the path below the root, percent-encoded."""
    return root + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in path.encode())


def _layout(head: bytes, url: str) -> tuple[tuple[int, int], np.dtype]:
    """(height, width) and dtype of a grey PNG, from its first 33 bytes."""
    if head[:8] != PNG or len(head) < 33 or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG (it starts {head[:16]!r}); params.files must choose the PNG frames "
                         "of the list (a multi-page TIFF is not read by this snippet)")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour != 0 or depth not in (8, 16):
        raise ValueError(f"{url}: a PNG of colour type {colour} with {depth} bits per sample; this snippet reads "
                         "frames of one grey sample (colour type 0) of 8 or 16 bits")
    return (height, width), np.dtype("uint8" if depth == 8 else "uint16")


def _frame(io: IO, url: str, pixels: bool) -> tuple[tuple[int, int], np.dtype, np.ndarray | None]:
    path = _fetch(io, url)
    with open(path, "rb") as fh:
        shape, dtype = _layout(fh.read(33), url)
        if not pixels:
            return shape, dtype, None
        fh.seek(0)
        a = imagecodecs.png_decode(fh.read())
    if a.shape != shape or a.dtype != dtype:
        raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, but its header says {dtype} {shape}")
    return shape, dtype, a


def _rows(io: IO, url: str) -> list[Row]:
    """The rows of a YOLO box table, in file order; an empty table has none."""
    data = _fetch(io, url).read_bytes()
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not a text file, so not a YOLO box table (it starts {data[:16]!r})") from None
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 5 or not fields[0].isascii() or not fields[0].isdigit():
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


def _paint(shape: tuple[int, int], rows: list[Row], mode: str, classes: list[str], overhang: int,
           url: str) -> np.ndarray:
    """Boxes filled, largest first, so the smaller of two overlapping boxes is on top (file order breaks ties).
    A box covers every pixel it touches: its edges, in pixels, are moved outwards to pixel boundaries, an edge
    within EDGE of a boundary being on it. instance: 1-based row number in the table; semantic: class id + 1.
    0 is background. A box may reach up to `overhang` pixels past the frame and is clipped to it; further out,
    or with nothing inside, it raises."""
    if len(rows) > 65535:
        raise ValueError(f"{url}: {len(rows)} boxes exceed uint16 ids")
    ny, nx = shape
    boxes = []
    for i, (cls, xc, yc, w, h) in enumerate(rows):
        if cls >= len(classes):
            raise ValueError(f"{url}: box {i + 1} has class id {cls}, but params.classes {classes} names ids "
                             f"0..{len(classes) - 1} only")
        x0, x1 = math.floor((xc - w / 2) * nx + EDGE), math.ceil((xc + w / 2) * nx - EDGE)
        y0, y1 = math.floor((yc - h / 2) * ny + EDGE), math.ceil((yc + h / 2) * ny - EDGE)
        over = max(-x0, -y0, x1 - nx, y1 - ny)
        if not (w > 0 and h > 0 and x0 < x1 and y0 < y1) or over > overhang:
            raise ValueError(f"{url}: box {i + 1} (class {cls}) is empty or reaches outside the {nx}x{ny} frame: "
                             f"pixels x {x0}..{x1}, y {y0}..{y1}"
                             + (f"; that is {over} px past the edge and params.overhang allows {overhang}"
                                if over > 0 else ""))
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, nx), min(y1, ny)
        if not (x0 < x1 and y0 < y1):
            raise ValueError(f"{url}: box {i + 1} (class {cls}) lies outside the {nx}x{ny} frame altogether")
        boxes.append((-(x1 - x0) * (y1 - y0), i, cls, x0, y0, x1, y1))
    out = np.zeros(shape, np.uint16)
    for _, i, cls, x0, y0, x1, y1 in sorted(boxes):
        out[y0:y1, x0:x1] = i + 1 if mode == "instance" else cls + 1
    return out


def _stated(entries: list[_Entry], names: tuple[str, ...]) -> tuple[str, ...] | None:
    """What the chosen entries say in the named attributes, when every one says the same; else None."""
    said = {tuple(e.attributes.get(n) for n in names) for e in entries}
    one = said.pop() if len(said) == 1 else None
    return one if one is not None and None not in one else None


def _voxel_size(entries: list[_Entry]) -> dict[str, float] | None:
    """nm per pixel along y and x, when every chosen entry states the same pixel size (attributes in um)."""
    said = _stated(entries, tuple(PIXEL_UM.values()))
    try:
        size = {axis: round(float(v) * 1000, 6) for axis, v in zip(PIXEL_UM, said or ())}
    except ValueError:
        return None
    return size if size and all(math.isfinite(v) and v > 0 for v in size.values()) else None


class _Planes:
    """One frame per z plane (zyx). `tables` is None for the frames themselves; for a label it holds the url of
    each frame's box table, or None for a frame without one (a background plane)."""

    def __init__(self, io: IO, frames: list[str], tables: list[str | None] | None, mode: str | None,
                 classes: list[str] | None, overhang: int, voxel_size_nm: dict[str, float] | None):
        self._io, self._frames, self._tables = io, frames, tables
        self._mode, self._classes, self._overhang = mode, classes, overhang
        self._last: tuple[int, np.ndarray] | None = None
        self._grid, self._stored, _ = _frame(io, frames[0], False)     # every frame must be like the first
        self.axes = "zyx"
        self.shape = (len(frames), *self._grid)
        self.dtype = self._stored if tables is None else np.dtype("uint16")
        self.voxel_size_nm = voxel_size_nm
        self.access = "plane"           # one file per plane, fetched and decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        rest = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[rest]       # IndexError when out of range, like numpy
        planes = [self._plane(k)[rest] for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *rest)]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._decoded(k))
        return self._last[1]

    def _decoded(self, k: int) -> np.ndarray:
        if self._tables is None:
            shape, dtype, a = _frame(self._io, self._frames[k], True)
            if (shape, dtype) != (self._grid, self._stored):
                raise ValueError(f"{self._frames[k]}: {dtype} {shape} differs from the first frame's {self._stored} "
                                 f"{self._grid} ({self._frames[0]}); the frames of one array must agree, so narrow "
                                 "params.files on this array and on its labels, and bind the others as an array "
                                 "of their own")
            return a
        table = self._tables[k]
        if table is None:
            # a frame the annotation list does not name has no boxes: background on the array's grid. The frame
            # is not fetched for that; the raw plane of the same frame checks its shape
            return np.zeros(self._grid, self.dtype)
        return _paint(self._grid, _rows(self._io, table), self._mode, self._classes, self._overhang, table)


def _tables(image_list: _List, annotations: _List, chosen: list[_Entry], pattern: str, root: str,
            without: int) -> list[str | None]:
    """The url of the box table of each chosen frame, None where the annotation list names none."""
    wanted = {e.path for e in chosen}
    table: dict[str, str] = {}
    for e in annotations.entries:
        image = e.attributes[SOURCE]
        if image in table:
            raise ValueError(f"{annotations.url}: {table[image]!r} and {e.path!r} both name {image!r} as their "
                             f"{SOURCE}, and a frame has one box table")
        table[image] = e.path
    stray = [i for i in table if i not in wanted and fnmatchcase(i, pattern)]
    if stray:
        raise ValueError(f"{len(stray)} table(s) of {annotations.url} name a {SOURCE} that params.files "
                         f"{pattern!r} matches and {image_list.url} does not hold, e.g. {_few(sorted(stray))}: "
                         "the two lists are not of one set of frames")
    none = [e.path for e in chosen if e.path not in table]
    if len(none) != without:
        raise ValueError(f"{len(none)} of the {len(chosen)} frame(s) that params.files {pattern!r} chooses are "
                         f"named by no table of {annotations.url}"
                         + (f", e.g. {_few(none)}" if none else "")
                         + f", and params.images_without_table is {without}. Set it to {len(none)} when the set "
                         "leaves out the table of a frame without objects (each such frame is then an "
                         "all-background plane); if every frame should have a table, the annotation list is "
                         "another set's or has lost entries")
    return [_url(root, table[e.path]) if e.path in table else None for e in chosen]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    for name in ("count", "images_without_table", "overhang"):
        if p.get(name) is not None and (isinstance(p[name], bool) or not isinstance(p[name], int) or p[name] < 0):
            raise ValueError(f"params.{name} must be a whole number, 0 or more, got {p[name]!r}")
    mode, classes = p.get("boxes"), p.get("classes")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES} (it makes the array a label of box tables), "
                         f"got {mode!r}")
    if mode is None:
        given = [k for k in ("classes", "images_without_table", "overhang") if p.get(k) is not None]
        if given:
            raise ValueError(f"params.{', params.'.join(given)} belong to a label array, which params.boxes "
                             f"({' or '.join(MODES)}) makes; an array of frames takes files, count and root only")
        if len(src.urls) != 1:
            raise ValueError(f"an array of frames takes exactly one url, the JSON file list that names them, got "
                             f"{len(src.urls)}; the annotation list goes on the label arrays (params.boxes)")
    elif len(src.urls) != 2:
        raise ValueError("a label array (params.boxes) takes two urls: the JSON file list that names the frames, "
                         f"as its raw array has it, and the annotation list that names the box tables, got "
                         f"{len(src.urls)}")
    lists = [_list(io, u) for u in src.urls]
    annotating = [all(SOURCE in e.attributes for e in li.entries) for li in lists]
    if sum(annotating) != (0 if mode is None else 1):
        raise ValueError(
            ("the url of an array of frames must be an image list, but every entry of "
             f"{lists[0].url} names a {SOURCE}: it is an annotation list. Give the list that names the frames, "
             "and this one as the second url of the label arrays (params.boxes)") if mode is None else
            (f"a label array needs one image list and one annotation list (every entry with a {SOURCE} "
             "attribute, the frame its table belongs to); of "
             + " and ".join(f"{li.url} ({'an annotation' if a else 'an image'} list)"
                            for li, a in zip(lists, annotating)) + " neither or both are annotation lists"))
    image_list = lists[annotating.index(False)]
    chosen = _chosen(image_list, p.get("files"))
    if p.get("count") is not None and p["count"] != len(chosen):
        raise ValueError(f"params.count is {p['count']}, but params.files {p['files']!r} matches {len(chosen)} "
                         f"paths of {image_list.url} (first {chosen[0].path!r}, last {chosen[-1].path!r}); the "
                         "list has changed, or the count is another array's")
    root = _root(image_list.url, p.get("root"))
    frames = [_url(root, e.path) for e in chosen]
    tables = None
    if mode is not None:
        annotations = lists[annotating.index(True)]
        tables = _tables(image_list, annotations, chosen, p["files"], root, p.get("images_without_table") or 0)
        if classes is None:
            ids = sorted({int(i) for e in annotations.entries
                          for i in re.findall(r"\d+", e.attributes.get("classes_present", ""))})
            raise ValueError("params.classes is needed: the class names in class id order, the first is id 0 (the "
                             "tables hold ids only; take the names from the dataset's description). "
                             + (f"The classes_present attributes of {annotations.url} name the ids {ids}"
                                if ids else f"{annotations.url} states no class ids"))
        if not isinstance(classes, list) or not 0 < len(classes) < 65535 or len(set(map(str, classes))) != len(classes) \
                or not all(isinstance(c, str) and c for c in classes):
            raise ValueError(f"params.classes must be a list of different class names, got {classes!r}")
    array = _Planes(io, frames, tables, mode, classes, p.get("overhang") or 0, _voxel_size(chosen))
    said = _stated(chosen, SIZE)
    if said is not None and said != tuple(str(n) for n in array.shape[1:]):
        raise ValueError(f"{frames[0]} is {array.shape[1]} high and {array.shape[2]} wide, but {image_list.url} "
                         f"says height {said[0]}, width {said[1]} of it: the list is not of these files")
    if said is None and any(n in e.attributes for e in chosen for n in SIZE):
        sizes: dict[tuple[str | None, ...], list[str]] = {}
        for e in chosen:
            sizes.setdefault(tuple(e.attributes.get(n) for n in SIZE), []).append(e.path)
        raise ValueError(f"params.files {p['files']!r} chooses frames of several sizes, and an array has one. "
                         f"{image_list.url} says (height, width): "
                         + "; ".join(f"{k} of {len(v)} ({_few(v)})" for k, v in sizes.items())
                         + ". Narrow params.files to the frames of one size, one array per size")
    if tables is not None:
        first = next((t for t in tables if t is not None), None)
        if first is not None:           # a first table that is no box table, or a class past the list, fails here
            _paint(array.shape[1:], _rows(io, first), mode, classes, p.get("overhang") or 0, first)
    return array
