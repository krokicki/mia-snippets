"""The class a CSV table gives each picture of a zip, where the table is a file of its own beside the zip and names
a picture by its file name WITHOUT the extension: a label over BMP, JPEG and PNG members, plane k holding the class
of picture k on the pixels picture k occupies, and 0 around them (`zyx`, uint8).

Such a deposit is a zip of pictures per split and a table per split beside it (Zenodo 25101676: `test.zip` with
`test/BS1_0002.bmp`, `test/MS1_2346.jpg`, ... and `test.csv` with the header `slide_id, phase, objective, mpp,
resolution_x, resolution_y, digital_zoom, source_lab` and one row per picture, `slide_id` = `BS1_0002`). BMP and
JPEG pictures of several sizes lie in one folder, so a binding reads them as several arrays, each with the snippet
that reads its format, and this snippet presents the table on the planes of either:

- bmp-png-tiff-zip-canvas-mixed-samples-i944 (BMP; `params.canvas` as the raw's): the members the glob matches,
  ordered by base name without extension with digit runs as numbers, each picture in the centre of its plane;
- jpeg-png-zip-rgb-glob (JPEG, PNG; no `params.canvas`): the members the glob matches, sorted by name as strings,
  every picture of the first one's height and width.

A member's row is the one whose `params.key_column` cell is the member's base name without its extension. The
table may hold the rows of other pictures (the binding's other arrays), which are passed over; every member the
glob chooses has one row, or the binding states how many have none (`params.members_without_row`, planes of 0).
The id is the 1-based position in `params.classes` of the row's `params.class_column` value.

`open_array` fetches the table, reads each zip's directory and the header of the first member. The rectangle a
picture occupies comes from its own header (the first 54 bytes of a BMP, a JPEG's frame header, a PNG's IHDR),
read when a plane of it is first read, once per array; no picture is decoded.
"""
import csv
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-stem-class-bmp-jpeg-zip-canvas-i1682"
BY_NUMBER = "bmp-png-tiff-zip-canvas-mixed-samples-i944"    # orders its planes by base name, digit runs as numbers
BY_NAME = "jpeg-png-zip-rgb-glob"                           # orders them by member name, as strings
ORDERS = ("number", "name")
PNG, BMP, SOI = b"\x89PNG\r\n\x1a\n", b"BM", b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}    # markers without a length: RST0 to RST7 and TEM
BMP_HEAD = 54               # a BMP's file header (14 bytes) and its BITMAPINFOHEADER (40)
HEAD = 1 << 16              # bytes of a member read at a time while its header is looked for
LISTED = 40                 # columns, values or folders named in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # member names, keys or rows named in an error
CUT = 60                    # characters of an example cell of a column with many values
MAX_CLASSES = 255           # ids are uint8, and 0 is "no class" and the fill
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole


class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


class _Member:
    """One picture: its open zip, its member name, the name errors call it by and its key, the base name without
    its extension."""

    def __init__(self, zf: ZipFile, url: str, member: str) -> None:
        self.zf, self.member, self.name = zf, member, f"{url}::{member}"
        base = member.rpartition("/")[2]
        self.key = base.rpartition(".")[0] or base

    def size(self) -> tuple[int, int]:
        """(height, width) from the member's header, a BMP's, a JPEG's or a PNG's by its first bytes: the start of
        the member is read, the picture is not decoded."""
        with self.zf.open(self.member) as f:
            start = f.read(HEAD)
            if start[:2] == SOI:
                return _jpeg_size(f, start, self.name)
        if start[:2] == BMP:
            if len(start) < BMP_HEAD:
                raise ValueError(f"{self.name}: a BMP of {len(start)} bytes has no complete header")
            header, width, height = struct.unpack_from("<Iii", start, 14)
            if header < 40 or width <= 0 or height == 0:
                raise ValueError(f"{self.name}: a BMP with a header of {header} bytes that says {width}x{height} "
                                 "(width x height); this snippet takes the size from a BITMAPINFOHEADER (40 bytes "
                                 f"or more), as {BY_NUMBER} reads it")
            return abs(int(height)), int(width)         # a negative height: the rows are stored top first
        if start[:8] == PNG and len(start) >= 24 and start[12:16] == b"IHDR":
            width, height = struct.unpack(">II", start[16:24])
            if not width or not height:
                raise ValueError(f"{self.name}: the PNG header says {height}x{width} (height x width)")
            return int(height), int(width)
        raise ValueError(f"{self.name} is not a BMP, a JPEG or a PNG (starts {start[:8]!r}); this snippet takes "
                         "the rectangle a picture occupies on its plane from the header of one of those three")


class _ClassPlanes:
    """The label: zyx, one plane per picture, the class id of picture k on the rectangle picture k occupies in the
    centre of plane k, 0 around it."""

    def __init__(self, members: list[_Member], ids: np.ndarray, canvas: tuple[int, int] | None) -> None:
        self._members, self._ids = members, ids     # in plane order; one uint8 per picture
        self._sizes: dict[int, tuple[int, int]] = {}
        self._given = canvas is not None            # else every picture has the first one's height and width
        self._canvas: tuple[int, int] = canvas if canvas is not None else members[0].size()
        self._size(0)                               # the first header: the members are pictures that fit
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (len(members), *self._canvas)
        self.dtype: np.dtype = ids.dtype
        # the table's pixel size (mpp) differs from picture to picture, and an array has one grid
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = "chunk"      # a box costs what it holds, and once per plane the start of its member

    def _size(self, k: int) -> tuple[int, int]:
        """Height and width of picture k, read from its header once; a picture that does not fit the planes
        raises, as the paired raw does when it reads it."""
        if k not in self._sizes:
            member = self._members[k]
            (h, w), (H, W) = member.size(), self._canvas
            if self._given and (h > H or w > W):
                raise ValueError(f"{member.name}: the picture is {h}x{w} (height x width), larger than "
                                 f"params.canvas {H}x{W}. The canvas is the paired raw's ({BY_NUMBER}), which "
                                 "crops nothing and raises on this picture too: give both a canvas that holds the "
                                 "largest picture, or narrow params.glob, in the raw as well, to the pictures of "
                                 "one size")
            if not self._given and (h, w) != (H, W):
                raise ValueError(f"{member.name}: the picture is {h}x{w} (height x width) and the first one, "
                                 f"{self._members[0].name}, {H}x{W}. Without params.canvas every picture has the "
                                 f"first one's size, as {BY_NAME} requires of its array: narrow params.glob, in "
                                 f"the raw as well, to the pictures of one size; or, where the raw is {BY_NUMBER}, "
                                 "give params.canvas, the raw's [height, width]")
            self._sizes[k] = (h, w)
        return self._sizes[k]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        # each axis as the indices it takes: an int gives a 0-d array (IndexError when out of range, like numpy)
        index = [np.arange(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]
        planes, rows, cols = (i.ravel() for i in index)
        out = np.zeros((planes.size, rows.size, cols.size), self.dtype)
        if rows.size and cols.size:
            H, W = self._canvas
            for i, k in enumerate(planes.tolist()):
                if not self._ids[k]:        # a picture without a class: 0 wherever it lies
                    continue
                h, w = self._size(k)
                top, left = (H - h) // 2, (W - w) // 2
                # the rows and columns asked for that lie in the picture: one run of the region, as it is a slice
                inside_y = np.flatnonzero((rows >= top) & (rows < top + h))
                inside_x = np.flatnonzero((cols >= left) & (cols < left + w))
                if inside_y.size and inside_x.size:
                    out[i, inside_y[0]:inside_y[-1] + 1, inside_x[0]:inside_x[-1] + 1] = self._ids[k]
        return out.reshape(tuple(n for axis in index for n in axis.shape))


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _cut(value: str) -> str:
    return repr(value if len(value) <= CUT else value[:CUT] + "...")


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header[:LISTED]):
        counts = Counter(table.column(i))
        if len(counts) <= SHOWN:
            values = _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], LISTED)
            out.append(f"{name!r} ({len(counts)} distinct: {values})")
        else:
            out.append(f"{name!r} ({len(counts)} distinct, e.g. {', '.join(_cut(v) for v in list(counts)[:3])})")
    return (f"the table has {len(table.rows)} rows and the columns {_more(out, LISTED)}. params.key_column is the "
            "one whose cell is a picture's file name without its extension, params.class_column the one that holds "
            "a picture's class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, quoted fields as the csv module reads them, UTF-8, a BOM accepted): a
    header line, then one row per picture. Names and cells lose the blanks around them. Empty lines are passed
    over; a row with another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a CSV table: the urls are the table (ending .csv) and the zip that "
                         "holds the pictures")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a CSV table this snippet reads") from e
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""))
    try:
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([repr(h) for h in header], LISTED)})")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per picture")
    return _Table(url, header, rows, lines)


def _column(table: _Table, name: object, param: str, what: str) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise ValueError(f"params.{param}: {name!r} {problem} {table.url}; {_columns(table)}")
    return found[0]


def _zip_holds(files: list[str]) -> str:
    """What the zips offer a glob: their folders, each with its files by extension."""
    kinds = Counter(f"{n.rpartition('/')[0] + '/' if '/' in n else ''}*"
                    f"{'.' + n.rpartition('.')[2] if '.' in n.rpartition('/')[2] else ''}" for n in files)
    return (f"the urls' zips hold {len(files)} files: {_more([f'{k} (x{kinds[k]})' for k in sorted(kinds)], LISTED)}"
            ". params.glob is the pattern that the paired raw's snippet is bound with")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole, as the raw snippets open it. It stays
    open: the header of a picture is read when a plane of it is."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): the urls are the table (ending .csv) and the zip that holds "
                         "the pictures, and the pattern for the pictures inside it goes in params.glob") from e


def _natural(key: str) -> list[tuple[int, int | str]]:
    """Sort key under which digit runs compare as numbers (image 9 before image 10), and before any other text:
    the order of bmp-png-tiff-zip-canvas-mixed-samples-i944 without its `key`."""
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.split(r"(\d+)", key) if t]


def _members(zips: list[tuple[ZipFile, str]], glob: object, count: object, order: object) -> list[_Member]:
    """The members that are the planes, in plane order: every member that is no folder and matches the glob (`*`
    crossing `/`), ordered as the paired raw orders them."""
    listed = [[n for n in z.namelist() if not n.endswith("/")] for z, _ in zips]
    offers = _zip_holds([n for names in listed for n in names])
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob is needed, a member name pattern such as 'test/*.bmp' (got {glob!r}); "
                         f"{offers}")
    by_name: list[_Member] = []         # per zip in the urls' order, sorted by name as strings
    for (z, url), names in zip(zips, listed):
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {offers}")
        by_name += [_Member(z, url, n) for n in matched]
    if count is not None and count != len(by_name):
        raise ValueError(f"params.count is {count}, but the urls and params.glob {glob!r} choose {len(by_name)} "
                         f"members; {offers}")
    first: dict[str, _Member] = {}
    for m in by_name:
        if m.key in first:
            raise ValueError(f"{first[m.key].name} and {m.name} have the same file name without extension, "
                             f"{m.key!r}, which is the key a row of the table is found by: a row is one picture's. "
                             f"Narrow params.glob, in the raw as well, to one of them; {offers}")
        first[m.key] = m
    by_number = sorted(by_name, key=lambda m: _natural(m.key))      # over all the zips, as i944 keys them
    if order is None:
        differ = next((k for k, (a, b) in enumerate(zip(by_number, by_name)) if a is not b), None)
        if differ is not None:
            raise ValueError(f"params.order is needed, one of {', '.join(repr(o) for o in ORDERS)}: the two raw "
                             f"snippets order these {len(by_name)} members differently, first at plane {differ}. "
                             f"'number' ({BY_NUMBER} without its `key`: by base name without extension, digit runs "
                             f"as numbers, over all the zips) has {by_number[differ].name} there; 'name' "
                             f"({BY_NAME}: by member name as strings, the zips in the urls' order) has "
                             f"{by_name[differ].name}. Give the one of the paired raw's snippet")
    return by_number if order == "number" else by_name


def _whole(value: object, param: str, what: str) -> int:
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"params.{param} is the number of {what}, a whole number from 0 (0 when left out), got "
                         f"{value!r}")
    return value


def _join(table: _Table, column: int, members: list[_Member], without: object) -> list[int]:
    """For each member, in order, the index of its row, or -1 for a member without one. Rows of other pictures
    are passed over. Refused: a member's key on several rows, and a number of members without a row that is not
    the one the binding states (0 when it states none)."""
    name = table.header[column]
    allowed = _whole(without, "members_without_row", "chosen members whose key no row holds")
    lines_of: dict[str, list[int]] = {}
    for k, key in enumerate(table.column(column)):
        lines_of.setdefault(key, []).append(k)
    rule = (f"A member's key is its file name without folders and without its extension (the first is "
            f"{members[0].member!r} -> {members[0].key!r}), and its row the one that holds the key in column "
            f"{name!r} (e.g. {', '.join(_cut(v) for v in table.column(column)[:3])})")
    twice = [m for m in members if len(lines_of.get(m.key, [])) > 1]
    if twice:
        listed = [f"{m.key!r} (x{len(lines_of[m.key])}: lines "
                  f"{_more([str(table.lines[k]) for k in lines_of[m.key]], 3)})" for m in twice]
        raise ValueError(f"column {name!r} of {table.url} holds the keys of {len(twice)} chosen members on more "
                         f"than one row: {_more(listed, EXAMPLES)}. A picture has one row, and this snippet does "
                         f"not choose between two. {rule}; {_columns(table)}")
    rows = [lines_of[m.key][0] if m.key in lines_of else -1 for m in members]
    lost = [m for m, r in zip(members, rows) if r < 0]
    if len(lost) != allowed:
        counted = (f"of the {len(members)} members that params.glob chooses, {len(members) - len(lost)} have a row "
                   f"and {len(lost)} have none; the table has {len(table.rows)} rows, "
                   f"{len(table.rows) - len(members) + len(lost)} of them of other pictures, which are passed over")
        raise ValueError(f"{len(lost)} members have no row, and params.members_without_row says {allowed}: "
                         f"{counted}. The members without a row: {_more([repr(m.member) for m in lost], EXAMPLES)}. "
                         f"{rule}. Where these pictures are truly without a class, params.members_without_row: "
                         f"{len(lost)} keeps them as planes of 0 (give the reason); otherwise the table, the glob "
                         f"or the key column is not the right one; {_columns(table)}")
    return rows


def _values(given: object) -> list[str] | None:
    """A list of class column values as text, or None for anything else."""
    if not isinstance(given, (list, tuple)):
        return None
    if not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in given):
        return None
    return [str(v).strip() for v in given]


def _class_ids(table: _Table, column: int, rows: list[int], classes: object, unlabelled: object) -> list[int]:
    """Each member's class id: the 1-based position in `classes` of its row's value in the class column, 0 for a
    value in `unlabelled` and for a member without a row. Refused: lists that leave out a value a chosen member
    has, name a value twice, or name one that no row of the table holds."""
    name = table.header[column]
    values = table.column(column)
    in_table = Counter(values)
    here = Counter(values[r] for r in rows if r >= 0)
    holds = (f"column {name!r} holds {len(in_table)} distinct values, each with its rows in the table and, of "
             "those, the rows of the members params.glob chooses: "
             + _more([f"{v!r} ({in_table[v]} rows, {here[v]} chosen)" for v in sorted(in_table)], LISTED))
    asks = (f"params.classes is the values of column {name!r} that are classes, in class id order (id = position, "
            f"from 1; at most {MAX_CLASSES}), written as the table writes them, and params.unlabelled the values, "
            "if any, whose pictures are 0 (no class). Together they name every value a chosen member has, each "
            "once; a value that only other rows of the table hold may be named too, so that the arrays of one "
            "binding share one list and one set of ids")
    named = _values(classes)
    none = [] if unlabelled is None else _values(unlabelled)
    if not named or len(named) > MAX_CLASSES or none is None:
        raise ValueError(f"params.classes is needed (got classes {classes!r}, unlabelled {unlabelled!r}): {asks}; "
                         f"{holds}")
    position: dict[str, int] = {}
    repeated: list[str] = []
    for value, k in [(v, 0) for v in none] + [(v, k) for k, v in enumerate(named, 1)]:
        if value in position:
            repeated.append(value)
        position[value] = k
    unnamed = sorted(set(here) - set(position))
    absent = [v for v in position if v not in in_table]
    if repeated or unnamed or absent:
        raise ValueError("params.classes and params.unlabelled do not fit the class column: "
                         f"{holds}"
                         f"{f'; named more than once: {repeated[:LISTED]}' if repeated else ''}"
                         f"{f'; on chosen members and not named: {unnamed[:LISTED]}' if unnamed else ''}"
                         f"{f'; named and on no row of the table: {absent[:LISTED]}' if absent else ''}. {asks}: a "
                         "picture whose value is not named has no id, and a value that no row has is not confirmed "
                         "by the file")
    return [position[values[r]] if r >= 0 else 0 for r in rows]


def _jpeg_size(f: BinaryIO, start: bytes, name: str) -> tuple[int, int]:
    """(height, width) from a JPEG's frame header (SOFn), found by walking the segments before it; the member is
    read on in pieces only as far as that header."""
    data = bytearray(start)

    def have(end: int) -> bool:
        while len(data) < end:
            more = f.read(max(HEAD, end - len(data)))
            if not more:
                return False
            data.extend(more)
        return True

    pos = 2
    while have(pos + 4):
        if data[pos] != 0xFF:
            raise ValueError(f"{name}: byte {pos} of the JPEG is {data[pos]:#04x}, not the start of a segment")
        marker = data[pos + 1]
        if marker == 0xFF:              # a fill byte before a marker
            pos += 1
        elif marker in BARE:
            pos += 2
        elif marker in (0xDA, 0xD9):    # the scan or the end of the image before any frame header
            raise ValueError(f"{name}: the JPEG has no frame header (SOF) before its image data")
        else:
            length = int.from_bytes(data[pos + 2:pos + 4], "big")
            if length < 2:
                raise ValueError(f"{name}: a JPEG segment at byte {pos} states a length of {length}")
            if marker in SOF:           # FF Cn, length (2), precision (1), height (2), width (2)
                if not have(pos + 9):
                    break
                height, width = struct.unpack(">HH", data[pos + 5:pos + 9])
                if not height or not width:
                    raise ValueError(f"{name}: the JPEG frame header says {height}x{width} (height x width)")
                return int(height), int(width)
            pos += 2 + length
    raise ValueError(f"{name}: the JPEG ends after {len(data)} bytes, before a frame header (SOF)")


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def _zip_urls(urls: list[str], io: IO) -> list[str]:
    """The zips the urls name, as the raw snippets take them: `<zip url>`, or `<outer zip url>::<inner zip
    member>` (a glob there stands for every inner zip it matches)."""
    out: list[str] = []
    for url in urls:
        inner = url.partition("::")[2]
        if inner and ("::" in inner or not inner.lower().endswith(".zip")):
            raise ValueError(f"{url}: a url names the zip that holds the pictures, as the paired raw's does "
                             f"({url.partition('::')[0]}; after '::' only a zip nested in it); the pattern for "
                             "the pictures inside it goes in params.glob, the raw's")
        out += io.expand(url)
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or not zips:
        raise ValueError(f"{NAME} takes the class table (one url ending .csv) and the zip or zips that hold the "
                         f"pictures (every other url, as the paired raw has them), got {list(src.urls)}")
    canvas, order, count = p.get("canvas"), p.get("order"), p.get("count")
    if canvas is not None and not (isinstance(canvas, (list, tuple)) and len(canvas) == 2 and all(
            isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, the `canvas` of the "
                         f"paired raw ({BY_NUMBER}), got {canvas!r}; without it the planes have the height and "
                         f"width of the first picture, as those of {BY_NAME} have")
    if order is not None and order not in ORDERS:
        raise ValueError(f"params.order must be one of {', '.join(repr(o) for o in ORDERS)}, got {order!r}: "
                         f"'number' is the plane order of {BY_NUMBER} without its `key` (by base name without "
                         f"extension, digit runs as numbers), 'name' that of {BY_NAME} (by member name as strings). "
                         "Left out, the two must be the same order for the chosen members")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, the number of planes of the paired raw, "
                         f"got {count!r}")
    table = _read_table(io.fetch(tables[0]), tables[0])
    key_column = _column(table, p.get("key_column"), "key_column",
                         "each picture's file name without its extension")
    class_column = _column(table, p.get("class_column"), "class_column", "each picture's class")
    opened = [(_open_zip(u, io), u) for u in _zip_urls(zips, io)]
    try:
        members = _members(opened, p.get("glob"), count, order)
        rows = _join(table, key_column, members, p.get("members_without_row"))
        ids = _class_ids(table, class_column, rows, p.get("classes"), p.get("unlabelled"))
        return _ClassPlanes(members, np.array(ids, dtype=np.uint8), None if canvas is None else (*canvas,))
    except BaseException:
        for z, _ in opened:
            z.close()
        raise
