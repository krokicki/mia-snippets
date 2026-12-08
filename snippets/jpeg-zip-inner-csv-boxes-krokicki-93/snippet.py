"""JPEG tiles of one size, chosen by glob from the members of one zip, one tile per z plane, or the boxes that a
CSV table inside the same zip gives for those tiles, filled on the same z stack.

The one url is the zip, or a JSON document whose `url` names it, or a dataset's page of the UQ RDM web app
(https://rdm.uq.edu.au/files/<uuid>): the zip of that dataset is asked from the RDM download API
(https://api.rdm.uq.edu.au/datasets/<uuid>/download), which answers such a document, and the link in it is signed
for an hour. The table (`params.table`, a member of the zip) has one row per box,
`img,celltype,xmin,xmax,ymin,ymax`: `img` the file name of a tile, the two x and the two y values the box's edges
in that tile's pixels, in either order.

`open_array` reads the zip's directory and decodes the first tile, whose size is every plane's; a box array reads
its table as well. `read` decodes the tiles it is asked for; a box plane decodes nothing.
"""
import csv
import json
import math
import re
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

COLUMNS = ("img", "celltype", "xmin", "xmax", "ymin", "ymax")   # the table's header; other columns are ignored
MODES = ("instance", "semantic")
LABEL_DTYPE = np.dtype("uint16")
DOCUMENT_MAX = 1 << 16      # bytes of a url that is no zip that are read as the JSON document naming one
REFUSED = (400, 401, 403)   # what a store answers a signed link it no longer takes
APP = re.compile(rb"<meta\s+name=[\"']uqrdm-app[\"']")      # what every page of the UQ RDM web app carries in its head
PAGE = re.compile(r"(https?)://([^/?#]+)/files/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/?",
                  re.IGNORECASE)                            # the address of a dataset's page in that app
Box = tuple[int, int, int, int, int, float]     # left, right, top, bottom (pixels, end exclusive), its id, its area


class _Zip:
    """The zip behind the binding's url: the url itself, or the link that the JSON document at the url gives, or
    the link that the download API gives for the dataset whose page the url is."""

    def __init__(self, url: str, io: IO):
        self.url, self._signed = url, ""
        found = _load(url, io)
        if not isinstance(found, ZipFile):
            document = _api(url, found)         # where the document is: the API's address for a dataset page
            if document != url:
                found = _load(document, io)
                if isinstance(found, ZipFile):
                    raise ValueError(f"{url}: the download API's address for this page, {document}, answers a zip, "
                                     "not the JSON document that names one; give that address as the url")
            link = _link(document, found)
            self._signed = _signing(link) + ("" if document == url else f", from {document}")
            try:
                found = _load(link, io)
            except Exception as e:
                raise self._refusal(e, "") or e
            if not isinstance(found, ZipFile):
                raise ValueError(f"{document}: the `url` of this JSON document, {_bare(link)}, is not a zip (it "
                                 f"starts {found[:16]!r})")
        self._zf = found
        self.names = [n for n in found.namelist() if not n.endswith("/")]

    def read(self, member: str) -> bytes:
        """The member's bytes, inflated and CRC-checked by zipfile."""
        try:
            return self._zf.read(member)
        except Exception as e:
            raise self._refusal(e, member) or e

    def _refusal(self, e: Exception, member: str) -> RuntimeError | None:
        """What to raise in place of `e` when it is the store refusing the document's link, else None. `io` raises
        the HTTP client's error, which carries the response; a snippet can import no name for it."""
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status not in REFUSED or not self._signed:
            return None
        what = f"{self.url}::{member}" if member else self.url
        return RuntimeError(
            f"{what}: the zip's store answered {status} to the link that the url's document gave ("
            f"{self._signed}): the link has run out, or the document was a stored one. `io` keeps what an address "
            "answered for the life of a process, so this snippet cannot ask for a new link; a new process gets "
            "one. A job that reads for longer than a link lasts needs the zip itself as the url (a manual:// "
            "drop), which this snippet reads the same way")


class _Stack:
    """The tiles of one zip as z planes: what the image array and the box array share."""
    access = "plane"            # one file per z plane: any y/x region costs decoding that whole tile
    voxel_size_nm = None        # neither the table nor these JPEGs give one (JFIF density is a print size)

    def __init__(self, zf: _Zip, names: list[str]):
        self._zf, self._names = zf, names
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in self.axes[1:])      # ([c,] y, x) within one plane
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return np.array(self._plane(range(len(self._names))[z])[idx])   # IndexError out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._names))[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def _build(self, k: int) -> np.ndarray:
        raise NotImplementedError


class _Images(_Stack):
    def __init__(self, zf: _Zip, names: list[str]):
        super().__init__(zf, names)
        first = self._first = _decode(zf, names[0])
        self.dtype = np.dtype(first.dtype)
        self.axes = "zyx" if first.ndim == 2 else "zcyx"        # the samples of a colour JPEG (R, G, B) are c
        self.shape = (len(names), *(() if first.ndim == 2 else (3,)), *first.shape[:2])

    def _build(self, k: int) -> np.ndarray:
        img = self._first if k == 0 else _decode(self._zf, self._names[k])
        if img.shape != self._first.shape or img.dtype != self.dtype:
            raise ValueError(f"{self._zf.url}::{self._names[k]} decodes as {img.dtype} {img.shape}, but the first "
                             f"tile, {self._names[0]}, as {self.dtype} {self._first.shape} (height, width, "
                             "samples); nothing is padded or cropped, so every tile of one array has one size. "
                             "Narrow params.glob to the tiles of one size")
        return img if img.ndim == 2 else np.moveaxis(img, 2, 0)


class _Boxes(_Stack):
    axes = "zyx"
    dtype = LABEL_DTYPE

    def __init__(self, zf: _Zip, names: list[str], table: str, mode: str, classes: list[str] | None):
        super().__init__(zf, names)
        self.shape = (len(names), *_decode(zf, names[0]).shape[:2])     # the size of the first tile, as the images'
        self._boxes = _rows(zf, table, names, self.shape[1:], mode, classes)   # per tile, in table order

    def _build(self, k: int) -> np.ndarray:
        """The boxes of tile k on zeros, each filled with its id; no tile is decoded for it."""
        plane = np.zeros(self.shape[1:], self.dtype)
        # the largest first, so that a box inside another stays visible; boxes of one area in table order
        for left, right, top, bottom, value, _ in sorted(self._boxes[k], key=lambda b: -b[5]):
            plane[top:bottom, left:right] = value
        return plane


def _load(url: str, io: IO) -> ZipFile | bytes:
    """The zip at `url`, by range when the server allows it and whole when not; or, when what is there is no zip,
    its first bytes."""
    try:
        fh = io.open(url)
        try:
            return ZipFile(fh)
        except (BadZipFile, ValueError):    # ValueError: a range file too short to hold a zip's end record
            fh.seek(0)
            return fh.read(DOCUMENT_MAX)
    except NeedsFetch:      # no Range (the RDM API answers its document so): the whole file
        path = io.fetch(url)
        try:
            return ZipFile(path)
        except BadZipFile:
            with open(path, "rb") as fh:
                return fh.read(DOCUMENT_MAX)


def _api(url: str, data: bytes) -> str:
    """Where the JSON document that names the zip is, `data` being the first bytes of `url`: the url itself, or,
    when `data` is a page of the UQ RDM web app, the download API's address for the dataset the url names. The
    page is the same for every dataset (the app fills it in the browser), so the dataset is read from the url:
    https://<host>/files/<uuid> is asked as https://api.<host>/datasets/<uuid>/download."""
    if not APP.search(data):
        return url
    page = PAGE.fullmatch(url)
    if not page:
        raise ValueError(f"{url} is a page of the UQ RDM web app, but not a dataset's, so it names no zip: a "
                         "dataset's page is https://<host>/files/<uuid> (the record's download_url), whose zip the "
                         "API at https://api.<host>/datasets/<uuid>/download gives a link to")
    scheme, host, uuid = page.groups()
    return f"{scheme}://api.{host}/datasets/{uuid}/download"


def _link(url: str, data: bytes) -> str:
    """The address of the zip that the JSON document `data`, read from `url`, gives as its `url`."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError:      # UnicodeDecodeError is one
        raise ValueError(f"{url} is neither a zip, nor a JSON document that names one, nor a page of the UQ RDM "
                         f"web app (it starts {data[:16]!r}); the url is the zip that holds the tiles and the "
                         "table, the download API's address for it, or the dataset's page "
                         "https://rdm.uq.edu.au/files/<uuid>") from None
    link = doc.get("url") if isinstance(doc, dict) else None
    if not (isinstance(link, str) and link.startswith(("https://", "http://"))):
        said = {k: v for k, v in doc.items() if k != "url"} if isinstance(doc, dict) else doc
        raise ValueError(f"{url}: a JSON document without a `url` that is the http(s) address of the zip, so there "
                         f"is nothing to read; it says {str(said)[:300]}")
    return link


def _bare(link: str) -> str:
    """A link without its query, for messages: a signature is not for a log."""
    return link.partition("?")[0]


def _signing(link: str) -> str:
    """When a signed link was made and how long it lasts, as its query says, for the error of a refused read."""
    query = dict(p.partition("=")[::2] for p in link.partition("?")[2].split("&"))
    made, lasts = query.get("X-Amz-Date"), query.get("X-Amz-Expires")
    return f"{_bare(link)}, signed {made} for {lasts} s" if made and lasts else _bare(link)


def _decode(zf: _Zip, member: str) -> np.ndarray:
    """The decoded image of one member as stored: (Y, X) or (Y, X, 3)."""
    data = zf.read(member)
    if data[:2] != b"\xff\xd8":
        raise ValueError(f"{zf.url}::{member} is not a JPEG (it starts {data[:4]!r})")
    a = np.asarray(imagecodecs.jpeg_decode(data))
    if a.ndim not in (2, 3) or (a.ndim == 3 and a.shape[2] != 3):
        raise ValueError(f"{zf.url}::{member} decodes as {a.dtype} {a.shape}; this snippet reads grey (Y, X) and "
                         "three-sample (Y, X, 3) JPEGs only")
    return a


def _offers(zf: _Zip, endings: tuple[str, ...]) -> str:
    """The folders of the zip that hold members with these endings, with their counts: what a glob can choose."""
    count: dict[str, int] = {}
    for n in zf.names:
        if n.lower().endswith(endings):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return f"the zip has no {' or '.join(endings)} member"
    kind = " or ".join(endings)
    shown = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    more = f" and {len(count) - len(shown)} more folders" if len(count) > len(shown) else ""
    return f"the zip's {kind} members are in " + ", ".join(
        f"'{f + '/' if f else ''}' ({c} files)" for f, c in shown) + more


def _tables(zf: _Zip) -> str:
    found = sorted(n for n in zf.names if n.lower().endswith(".csv"))
    return f"the zip's .csv members are {found[:20]}" if found else "the zip has no .csv member"


def _rows(zf: _Zip, member: str, names: list[str], size: tuple[int, int], mode: str,
          classes: list[str] | None) -> list[list[Box]]:
    """The table's boxes per tile (z plane), each with the id it is filled with."""
    table, (height, width) = f"{zf.url}::{member}", size
    try:
        text = zf.read(member).decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{table} is not UTF-8 text ({e}); params.table is the CSV table of boxes") from None
    rows = list(csv.reader(StringIO(text, newline="")))
    header = [c.strip() for c in rows[0]] if rows else []
    if any(header.count(c) != 1 for c in COLUMNS):
        raise ValueError(f"{table}: the header must name each of the columns {', '.join(COLUMNS)} once (one row "
                         f"per box), but it is {header[:20]}")
    col = [header.index(c) for c in COLUMNS]
    index: dict[str, int] = {}
    for k, n in enumerate(names):
        if index.setdefault(n.rpartition("/")[2], k) != k:
            raise ValueError(f"params.glob matches two members with the file name {n.rpartition('/')[2]!r}; the "
                             "table names a tile by its file name alone, so anchor the glob at one folder")
    found: dict[str, int] = {}
    cells: list[tuple[int, list[str]]] = []
    for line, row in enumerate(rows[1:], start=2):
        if not row:
            continue                        # a blank line
        if len(row) != len(header):
            raise ValueError(f"{table} line {line}: {len(row)} cells under a header of {len(header)}")
        cell = [row[c].strip() for c in col]
        found[cell[1]] = found.get(cell[1], 0) + 1
        cells.append((line, cell))
    offered = ", ".join(f"{c} ({n} rows)" for c, n in sorted(found.items()))
    if mode == "semantic":
        if classes is None:
            raise ValueError("params.classes is required with boxes: semantic: the table's celltype values in id "
                             f"order (a box is filled with the 1-based position of its value). {table} has: {offered}")
        unlisted = sorted(set(found) - set(classes))
        if unlisted:
            raise ValueError(f"{table}: celltype values {unlisted} are not in params.classes, so their boxes would "
                             f"have no id. The table has: {offered}")
    ids = {c: i for i, c in enumerate(classes or [], start=1)}
    boxes: list[list[Box]] = [[] for _ in names]
    missing: dict[str, int] = {}
    for line, (name, cls, *edges) in cells:
        k = index.get(name)
        if k is None:
            missing[name] = missing.get(name, 0) + 1
            continue
        try:
            x1, x2, y1, y2 = (float(c) for c in edges)
            if not all(math.isfinite(v) for v in (x1, x2, y1, y2)):
                raise ValueError
        except ValueError:
            raise ValueError(f"{table} line {line}: xmin, xmax, ymin, ymax must be finite numbers, got "
                             f"{edges}") from None
        # the two x and the two y are the box's edges in either order (a rectangle dragged leftwards or upwards)
        x1, x2, y1, y2 = min(x1, x2), max(x1, x2), min(y1, y2), max(y1, y2)
        if not (0 <= x1 and x2 <= width and 0 <= y1 and y2 <= height):
            raise ValueError(f"{table} line {line}: the box x {x1}..{x2}, y {y1}..{y2} of {name} does not lie on a "
                             f"tile of {height}x{width} (height x width, the first tile's); the table's numbers "
                             "are pixels of the tiles params.glob matches")
        value = ids[cls] if mode == "semantic" else len(boxes[k]) + 1
        if value > np.iinfo(LABEL_DTYPE).max:
            raise ValueError(f"{table} line {line}: id {value} does not fit {LABEL_DTYPE}")
        # every pixel the box touches; a box without area (xmin = xmax or ymin = ymax) touches none
        boxes[k].append((math.floor(x1), math.ceil(x2), math.floor(y1), math.ceil(y2), value, (x2 - x1) * (y2 - y1)))
    if missing:
        raise ValueError(f"{table}: {sum(missing.values())} rows name {len(missing)} files that are not among the "
                         f"{len(names)} tiles params.glob matches, e.g. {sorted(missing)[:5]}; the tiles are named "
                         f"like {sorted(index)[:3]}. Every row must belong to a tile of the array: give the glob "
                         "of the table's own tiles")
    return boxes


def open_array(src: Source, io: IO) -> Array:
    glob, table = src.params.get("glob"), src.params.get("table")
    mode, classes = src.params.get("boxes"), src.params.get("classes")
    urls = list(src.urls)
    if len(urls) != 1 or "::" in urls[0]:
        raise ValueError("urls: one plain url, the zip that holds the tiles and the table, or the address of a JSON "
                         "document whose `url` is that zip, or the dataset's page in the UQ RDM web app "
                         "(https://rdm.uq.edu.au/files/<uuid>); the tiles go in params.glob and the table in "
                         f"params.table. Got {urls}")
    if classes is not None:
        if mode != "semantic":
            raise ValueError("params.classes is for boxes: semantic only; boxes: instance numbers the rows")
        if not (isinstance(classes, list) and classes and all(isinstance(c, str) and c for c in classes)
                and len(set(classes)) == len(classes)):
            raise ValueError(f"params.classes must be a list of distinct celltype values (strings), got {classes!r}")
    if mode is not None and mode not in MODES:
        raise ValueError(f"params.boxes must be one of {MODES}, got {mode!r}: 'instance' fills each box with its "
                         "1-based number among its tile's rows, 'semantic' with the id of its celltype")
    zf = _Zip(urls[0], io)
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be a member name pattern such as 'data/images/*.jpeg', got {glob!r}; "
                         f"{_offers(zf, ('.jpeg', '.jpg'))}")
    names = sorted(n for n in zf.names if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {urls[0]} matches params.glob {glob!r}; {_offers(zf, ('.jpeg', '.jpg'))}")
    if table is None and mode is None:
        return _Images(zf, names)
    if mode is None:
        raise ValueError(f"params.boxes is required with params.table (a box array): one of {MODES}. 'instance' "
                         "fills each box with its 1-based number among its tile's rows, 'semantic' with the id of "
                         "its celltype")
    if not isinstance(table, str) or table not in zf.names:
        raise ValueError(f"params.table must be the member name of the CSV table of boxes (required with "
                         f"params.boxes), got {table!r}; {_tables(zf)}")
    return _Boxes(zf, names, table, mode, classes)
