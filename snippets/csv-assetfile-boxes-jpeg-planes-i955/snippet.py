"""The boxes of a CSV table `assetFile,xmin,ymin,xmax,ymax,label_str`, each filled on the z plane of the JPEG
image its row names.

The images are the JPEG members of a zip, one per z plane, as jpeg-zip-glob stacks them, and the table beside
the zip has one row per box: `assetFile` is the file name of the image the box is on, the four numbers are the
box's edges in pixels of that image (x across, y down) and `label_str` is its class. The urls are the table and
then the zip, and `params.glob` is the raw array's glob, so the planes are the raw's planes in the raw's order.
A box is filled with its number among the boxes of its image, from 1; an image without rows is a plane of
background.

The table states no image size: the planes' height and width are read from the frame header of the first
image.

`open_array` reads the table whole, the zip's directory and the start of that one image. `read` paints from
memory.
"""
import csv
import math
from fnmatch import fnmatchcase
from io import StringIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

SNIPPET = "csv-assetfile-boxes-jpeg-planes-i955"
SHOWN = 8                   # names, rows or values quoted in an error
NAME, CLASS = "assetFile", "label_str"
EDGES = ("xmin", "ymin", "xmax", "ymax")
BINARY_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"\xff\xd8\xff", b"\x89PNG", b"II*\0", b"MM\0*")
HEAD = 1 << 16              # bytes of a JPEG read at a time while looking for its frame header
# the markers that start a frame header (SOF0..SOF15); 0xC4, 0xC8 and 0xCC are tables and an extension
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
LABEL_DTYPE = np.dtype("uint16")
Region = dict[str, int | slice]


def _some(items: list[str]) -> str:
    """The first SHOWN of a list, for an error."""
    return ", ".join(items[:SHOWN]) + (f", ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _folders(names: list[str]) -> str:
    """What a zip offers params.glob: its folders that hold .jpg/.jpeg members, with their counts, for an error."""
    count: dict[str, int] = {}
    for n in names:
        if n.lower().endswith((".jpg", ".jpeg")):
            folder = n.rpartition("/")[0]
            count[folder] = count.get(folder, 0) + 1
    if not count:
        return "the zip has no .jpg or .jpeg member"
    most_first = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [f"'{f + '/' if f else ''}*.jpg' ({c} files)" for f, c in most_first]
    return "the zip's JPEG members are in " + ", ".join(shown[:20]) + (
        f" and {len(shown) - 20} more folders" if len(shown) > 20 else "")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole (a server without Range): as
    jpeg-zip-glob opens it, so both read the same cached blocks of it."""
    try:
        return ZipFile(io.open(url))
    except NeedsFetch:
        return ZipFile(io.fetch(url))


def _fetch_bytes(io: IO, url: str) -> bytes:
    """The whole table: read by range, or staged where ranges will not do (a server without Range)."""
    try:
        with io.open(url) as fh:
            return fh.read()
    except NeedsFetch:
        return io.fetch(url).read_bytes()


def _jpeg_size(zf: ZipFile, member: str, url: str) -> tuple[int, int]:
    """(height, width) of a JPEG member, from its frame header (SOFn): the size of the grid its decoder gives,
    which is the raw's plane. The segments before it (an Exif block with its thumbnail, tables) are stepped over
    by their lengths; bytes that are no marker are passed by as libjpeg passes them. Only the start of the member
    is read (and inflated, where it is deflated), and no pixel is decoded."""
    with zf.open(member) as fh:
        data = fh.read(HEAD)
        if data[:2] != b"\xff\xd8":
            raise ValueError(f"{url} is not a JPEG (it starts {data[:8]!r}). It is the first image params.glob "
                             "matches, whose frame header gives the planes' height and width: give the glob of "
                             "the raw array, which matches its image files only (a macOS sidecar "
                             "'__MACOSX/.../._name.jpg' is not an image)")

        def have(n: int) -> bool:
            """Whether the file has `n` bytes, reading on until it is known."""
            nonlocal data
            while len(data) < n:
                more = fh.read(max(HEAD, n - len(data)))
                if not more:
                    return False
                data += more
            return True

        pos = 2
        while have(pos + 2):
            if data[pos] != 0xFF:                       # not at a marker: on to the next 0xFF
                at = data.find(b"\xff", pos)
                pos = len(data) if at < 0 else at
                continue
            marker = data[pos + 1]
            if marker == 0xFF:                          # a fill byte before the marker
                pos += 1
                continue
            pos += 2
            if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                continue                                # no marker (a stuffed 0xFF) or a marker without a segment
            if marker in (0xD9, 0xDA) or not have(pos + 2):
                break                                   # the scan or the end of the image, and no frame before it
            length = int.from_bytes(data[pos:pos + 2], "big")
            if marker in SOF:
                if length < 8 or not have(pos + 7):
                    break
                height, width = (int.from_bytes(data[pos + i:pos + i + 2], "big") for i in (3, 5))
                if height < 1 or width < 1:
                    raise ValueError(f"{url}: its frame header states the size {height} x {width} (height x "
                                     "width), which is no plane")
                return height, width
            pos += max(length, 2)
    raise ValueError(f"{url}: a JPEG without a frame header (SOF) before its scan, so the planes' height and "
                     "width are not known")


def _table(url: str, data: bytes) -> tuple[list[str], list[list[str]]]:
    """Header and rows of the table; every row must have the header's number of cells."""
    if data.startswith(BINARY_MAGIC):
        raise ValueError(f"{url} is not a text table (it starts {data[:4]!r}): the first url must be the CSV "
                         "table of boxes, the second the zip of images")
    try:
        rows = [r for r in csv.reader(StringIO(data.decode("utf-8-sig"), newline="")) if any(c.strip() for c in r)]
    except (UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"{url}: not a UTF-8 comma-separated table: {e}") from None
    if len(rows) < 2:
        raise ValueError(f"{url}: a table needs a header and at least one row; it has {len(rows)} line(s)"
                         + (f", the first {','.join(rows[0])[:120]!r}" if rows else ""))
    for n, r in enumerate(rows[1:], 2):
        if len(r) != len(rows[0]):
            raise ValueError(f"{url}: row {n} has {len(r)} cells, the header {len(rows[0])}: "
                             f"{','.join(r)[:120]!r}")
    return [h.strip() for h in rows[0]], [[c.strip() for c in r] for r in rows[1:]]


def _columns(header: list[str], rows: list[list[str]]) -> str:
    """What the table offers: its headers, each with the first row's cell (whole, so that a name can be read)."""
    shown = [f"{h!r} (e.g. {rows[0][i][:120]!r})" for i, h in enumerate(header)]
    return ", ".join(shown[:40]) + (f", ... ({len(shown)} in all)" if len(shown) > 40 else "")


def _number(cell: str, where: str) -> float:
    try:
        value = float(cell)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"{where}: {cell[:40]!r} is not a number")
    return value


class _Boxes:
    """Filled boxes on the planes of a stack, each plane a (ny, nx) grid. A pixel holds the value of the smallest
    box of its plane that covers it (boxes are painted largest first, table order breaking ties); 0 where none
    does."""
    voxel_size_nm = None        # a table of pixel boxes states no pixel size, and neither does a JPEG
    access = "plane"            # the boxes are in memory after open: a whole plane costs no more than a part of it
    dtype = LABEL_DTYPE

    def __init__(self, n_planes: int, grid: tuple[int, int], plane_of: np.ndarray, boxes: np.ndarray,
                 values: np.ndarray):
        # one image is a plane without a z axis, several are a stack: as jpeg-zip-glob shapes the images
        self.axes = "zyx" if n_planes > 1 else "yx"
        self.shape = ((n_planes,) if n_planes > 1 else ()) + grid
        self._planes: dict[int, tuple[np.ndarray, np.ndarray]] = {}     # plane: rows of y0, x0, y1, x1; values
        for z in np.unique(plane_of).tolist():
            b, v = boxes[plane_of == z], values[plane_of == z]
            order = np.argsort(-(b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]), kind="stable")
            self._planes[z] = (b[order], v[order])

    def _plane(self, z: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0:y1 and columns x0:x1 of plane z."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if z in self._planes:
            b, values = self._planes[z]
            for k in np.flatnonzero((b[:, 0] < y1) & (b[:, 2] > y0) & (b[:, 1] < x1) & (b[:, 3] > x0)):
                by0, bx0, by1, bx1 = (int(v) for v in b[k])
                out[max(by0, y0) - y0:min(by1, y1) - y0, max(bx0, x0) - x0:min(bx1, x1) - x0] = values[k]
        return out

    def read(self, region: Region) -> np.ndarray:
        # the indices asked for on each axis, as numpy takes them (IndexError when out of range)
        asked = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        if "z" not in self.axes:
            asked.insert(0, np.int64(0))
        zs, rows, cols = (np.atleast_1d(a) for a in asked)
        out = np.zeros((len(zs), len(rows), len(cols)), self.dtype)
        if out.size:
            y0, y1, x0, x1 = int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1
            for i, z in enumerate(zs.tolist()):
                if z in self._planes:
                    out[i] = self._plane(z, y0, y1, x0, x1)[np.ix_(rows - y0, cols - x0)]
        return out[tuple(0 if a.ndim == 0 else slice(None) for a in asked)]


def open_array(src: Source, io: IO) -> Array:
    glob, label = src.params.get("glob"), src.params.get("label")
    if label is not None and (not isinstance(label, str) or not label):
        raise ValueError(f"params.label must be one value of the table's {CLASS!r} column (a string), got {label!r}")
    if len(src.urls) != 2 or any("::" in u for u in src.urls):
        raise ValueError(f"{SNIPPET} reads two plain urls: the CSV table of boxes, then the zip of JPEG images "
                         "(the raw array's url); the images inside the zip go in params.glob, as on the raw. "
                         f"Got {list(src.urls)}")
    table_url, zip_url = src.urls

    # the planes: the zip's members that the glob matches, sorted by name, as jpeg-zip-glob takes them
    try:
        zf = _open_zip(zip_url, io)
    except BadZipFile as e:
        raise ValueError(f"{zip_url} is not a zip ({e}); the first url is the table, the second the zip of "
                         "images") from None
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob must be the raw array's glob, a pattern over the zip's member names such "
                         f"as 'images/*.jpg', got {glob!r}; {_folders(zf.namelist())}")
    members = sorted(n for n in zf.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
    if not members:
        raise ValueError(f"no member of {zip_url} matches params.glob {glob!r}; {_folders(zf.namelist())}")
    plane_at: dict[str, int] = {}
    for z, member in enumerate(members):
        name = member.rpartition("/")[2]
        other = plane_at.setdefault(name, z)
        if other != z:
            raise ValueError(f"params.glob {glob!r} matches two members with the file name {name!r} "
                             f"({members[other]!r} and {member!r}); a row names its image by the file name "
                             "alone, so anchor the glob at one folder")
    offered = (f"params.glob {glob!r} matches {len(members)} of the zip's members, {members[0]!r}"
               + (f" to {members[-1]!r}" if len(members) > 1 else ""))

    # the table
    header, rows = _table(table_url, _fetch_bytes(io, table_url))
    lacking = [c for c in (NAME,) + EDGES + (CLASS,) if header.count(c) != 1]
    if lacking:
        raise ValueError(f"{table_url}: this snippet reads a table with one column each of {NAME!r} (the image "
                         f"file a row is on), {', '.join(map(repr, EDGES))} (the edges of its box in pixels) "
                         f"and {CLASS!r} (its class); this table has not exactly one "
                         f"{_some([repr(c) for c in lacking])}. Its columns are {_columns(header, rows)}")
    at_name, at_class, at_edge = header.index(NAME), header.index(CLASS), [header.index(c) for c in EDGES]

    # the rows that are drawn: all of them in a table of one class, else those of the class the binding names
    classes: dict[str, int] = {}
    for r in rows:
        classes[r[at_class]] = classes.get(r[at_class], 0) + 1
    has = ", ".join(f"{c!r} ({n} rows)" for c, n in sorted(classes.items()))
    if label is None and len(classes) > 1:
        raise ValueError(f"{table_url}: the column {CLASS!r} has {len(classes)} values: {has}. A box is filled "
                         "with its number among the boxes of its image, which says nothing of its class, so one "
                         "array is the boxes of one class: name it in params.label")
    if label is not None and label not in classes:
        raise ValueError(f"{table_url}: params.label {label!r} is not a value of the column {CLASS!r}, which "
                         f"has: {has}")
    drawn = [(n, r) for n, r in enumerate(rows, 2) if label is None or r[at_class] == label]

    # each row's plane: the image whose file name is the row's cell
    plane_of = np.zeros(len(drawn), np.int64)
    unknown: list[str] = []
    for i, (n, r) in enumerate(drawn):
        z = plane_at.get(r[at_name].replace("\\", "/").rsplit("/", 1)[-1])
        if z is None:
            unknown.append(f"row {n} {r[at_name][:120]!r}")
        plane_of[i] = -1 if z is None else z
    if unknown:
        raise ValueError(f"{table_url}: {len(unknown)} of the {len(drawn)} rows name in {NAME!r} a file that is "
                         f"not among the images: {_some(unknown)}; {offered}. A cell "
                         "must be the whole file name of one image, and every row must be on a plane of the "
                         "array: give the table of these images and the raw array's glob")

    # the grid, and each row's box on it
    first = f"{zip_url}::{members[0]}"
    ny, nx = _jpeg_size(zf, members[0], first)
    boxes = np.zeros((len(drawn), 4), np.int64)
    for i, (n, r) in enumerate(drawn):
        where = f"{table_url} row {n} ({', '.join(f'{c} {r[at]}' for c, at in zip(EDGES, at_edge))})"
        x0, y0, x1, y1 = (_number(r[at], where) for at in at_edge)
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"{where}: the box is empty or inside out; xmax and ymax must lie beyond xmin and "
                             "ymin")
        # a pixel is in the box when its centre is: column c when xmin <= c + 0.5 < xmax, and so the rows.
        # Whole-number edges, as this table has them, give columns xmin .. xmax - 1 and rows ymin .. ymax - 1
        ya, xa, yb, xb = (math.ceil(v - 0.5) for v in (y0, x0, y1, x1))
        if yb <= 0 or xb <= 0 or ya >= ny or xa >= nx:
            raise ValueError(f"{where}: the box lies outside the {ny} x {nx} (height x width) plane that the "
                             f"frame header of {first} states; the edges are x (columns) and y (rows) in pixels "
                             "of the image files, so this table is not of these images")
        boxes[i] = max(ya, 0), max(xa, 0), min(yb, ny), min(xb, nx)     # over the edge: the part on the plane

    # each row's value: its box's number among the boxes of its image, from 1, in table order. A row that repeats
    # an earlier row of its image (the same four edges: the table has such rows) is that box again, not a new one
    values = np.zeros(len(drawn), LABEL_DTYPE)
    number: dict[tuple[int, ...], int] = {}     # (plane, y0, x0, y1, x1) -> the box's number on its plane
    count: dict[int, int] = {}                  # plane -> its boxes so far
    for i, z in enumerate(plane_of.tolist()):
        key = (z, *boxes[i].tolist())
        if key not in number:
            number[key] = count[z] = count.get(z, 0) + 1
            if count[z] > np.iinfo(LABEL_DTYPE).max:
                raise ValueError(f"{table_url}: {members[z]!r} has more than {np.iinfo(LABEL_DTYPE).max} boxes, "
                                 f"which {LABEL_DTYPE} does not number")
        values[i] = number[key]
    return _Boxes(len(members), (ny, nx), plane_of, boxes, values)
