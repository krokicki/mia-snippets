"""The per-image class column of a CSV table as a label over the PNG members of a zip: plane k is filled with the
class of the image that is plane k.

Such a dataset is a zip of small image patches, one PNG per patch, and a CSV beside it with one row per patch: a
column that holds the patch's file name and a column that holds its class as text
(MIDOG25_Atypical_Classification_Train_Set.csv of Zenodo 16044804: `image_id` = `1.png`, `majority` = `AMF` or
`NMF`, 11,937 rows for the 11,937 PNG members of MIDOG25_Atypical_Classification_Train_Set.zip). The images are
read by jpeg-png-zip-rgb-glob, zcyx, one member per z plane, the members the glob matches sorted by name as
strings. This snippet presents the table on that grid, zyx uint8: the same members in the same order, and every
pixel of plane k the 1-based position in `params.classes` of the class of member k's row. A class is painted
over the whole of its patch, as hdf5-patch-class-vector-i740 paints a patch's class number.

The table and the members must be the same set: a member without a row, a row without a member, two rows for one
image, and a class value the binding does not name are each refused, with what the file holds. The table is
fetched whole and the zip's directory is read when the array is opened; of the images only the PNG header of the
first member is read, for the height and width. A read of a region touches no file.
"""
import csv
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-image-class-png-zip-glob-i948"
PNG = b"\x89PNG\r\n\x1a\n"
LISTED = 40                 # columns, values or folders named in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 10               # file names or rows named in an error
MAX_CLASSES = 255           # ids are uint8, 0 is never used
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole


class _Table:
    """A CSV table as text: the header's names, and each data row with the line it starts on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


class _ClassPlanes:
    """The label: zyx, one plane per image, every pixel of plane k the class id of image k."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                         # one uint8 per image, in the order of the planes
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # neither a class table nor a PNG header has one
        self.access: str = "chunk"              # a box costs what it holds: nothing is fetched or decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[1:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str]) -> str:
    """The distinct values with the rows that have each, as an error names them."""
    counts = Counter(values)
    return _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], LISTED)


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header[:LISTED]):
        values = table.column(i)
        distinct = len(set(values))
        if distinct <= SHOWN:
            out.append(f"{name!r} ({distinct} distinct: {_counts(values)})")
        else:
            first = list(dict.fromkeys(values))[:3]
            out.append(f"{name!r} ({distinct} distinct, e.g. {', '.join(repr(v) for v in first)})")
    return (f"the table has {len(table.rows)} rows and the columns {_more(out, LISTED)}. params.image_column is "
            "the one that holds each image's file name, params.class_column the one that holds its class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, UTF-8, a BOM accepted): a header line, then one row per image.
    Names and cells lose the blanks around them. Empty lines are passed over; a row with another number of
    fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a CSV table: the urls are the table (ending .csv) and the zip that "
                         "holds the images")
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
            start = reader.line_num             # the line a row ends on; rows of a class table are one line
            if not row or not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {start}: {len(cells)} fields, but the header names {len(header)} "
                                 f"columns ({_more([repr(h) for h in header], LISTED)})")
            else:
                rows.append(cells)
                lines.append(start)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per image")
    return _Table(url, header, rows, lines)


def _column(table: _Table, name: object, param: str, what: str) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise KeyError(f"params.{param}: {name!r} {problem} {table.url}; {_columns(table)}")
    return found[0]


def _class_ids(table: _Table, column: int, classes: object) -> list[int]:
    """Each row's class id: the 1-based position in `classes` of the row's value in the class column. Refused:
    a list that is not exactly the values the column holds."""
    name = table.header[column]
    values = table.column(column)
    holds = f"column {name!r} holds {len(set(values))} distinct values, each with its rows: {_counts(values)}"
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, (list, tuple)) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {name!r} in class id order (id = "
                         f"position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}); {holds}. Name "
                         "exactly these, in the order the record lists its classes")
    position = {str(c): k + 1 for k, c in enumerate(named)}
    present = set(values)
    unnamed = sorted(present - set(position))
    absent = [c for c in position if c not in present]
    if unnamed or absent:
        raise ValueError(f"params.classes {list(position)} is not the values of the class column: {holds}"
                         f"{f'; in the column and not named: {unnamed[:LISTED]}' if unnamed else ''}"
                         f"{f'; named and on no row: {absent[:LISTED]}' if absent else ''}. Name exactly the "
                         "column's values: a row whose value is not a class has no id, and a class that no row has "
                         "is not confirmed by the file")
    return [position[v] for v in values]


def _zip_holds(files: list[str]) -> str:
    """What the zip offers a glob: its folders, each with its files by extension."""
    kinds = Counter(f"{n.rpartition('/')[0] + '/' if '/' in n else ''}*"
                    f"{'.' + n.rpartition('.')[2] if '.' in n.rpartition('/')[2] else ''}" for n in files)
    return (f"the zip holds {len(files)} files: {_more([f'{k} (x{kinds[k]})' for k in sorted(kinds)], LISTED)}. "
            "params.glob is the pattern that the paired raw's snippet (jpeg-png-zip-rgb-glob) is bound with")


def _members(z: ZipFile, url: str, glob: object) -> list[str]:
    """The members that are the planes, in plane order: as jpeg-png-zip-rgb-glob chooses and sorts them (every
    member that is no folder and matches the glob, `*` crossing `/`, sorted by name as strings)."""
    files = [n for n in z.namelist() if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob is needed, a member name pattern such as 'images/*.png' (got {glob!r}); "
                         f"{_zip_holds(files)}")
    names = sorted(n for n in files if fnmatchcase(n, glob))
    if not names:
        raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_zip_holds(files)}")
    return names


def _pair(table: _Table, column: int, names: list[str], url: str) -> list[int]:
    """For each member, in order, the index of its row: the one whose image column equals the member's file name
    (its name without folders). Refused: two rows for one image, two members with one file name, a member without
    a row and a row without a member."""
    name = table.header[column]
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # an image named by several rows: the lines of all of them
    for k, image in enumerate(table.column(column)):
        if image in row_of:
            again.setdefault(image, [table.lines[row_of[image]]]).append(table.lines[k])
        row_of.setdefault(image, k)
    if again:
        twice = [f"{image!r} (x{len(at)}: lines {_more([str(n) for n in at], 3)})" for image, at in again.items()]
        raise ValueError(f"column {name!r} of {table.url} names {len(again)} images more than once: "
                         f"{_more(twice, EXAMPLES)}. An image has one row, and this snippet does not choose "
                         f"between two; {_columns(table)}")
    member_of: dict[str, str] = {}
    for n in names:
        base = n.rpartition("/")[2]
        if base in member_of:
            raise ValueError(f"{url}: the glob matches two members with the file name {base!r} ({member_of[base]!r} "
                             f"and {n!r}), so column {name!r} cannot tell them apart; narrow params.glob to one "
                             "folder")
        member_of[base] = n
    no_row = [n for base, n in member_of.items() if base not in row_of]
    no_member = [image for image in row_of if image not in member_of]
    if no_row or no_member:
        found = [f"{len(names)} members match the glob and column {name!r} names {len(row_of)} images"]
        if no_row:
            found.append(f"{len(no_row)} members have no row: {_more([repr(n) for n in no_row], EXAMPLES)}")
        if no_member:
            listed = [f"{image!r} (line {table.lines[row_of[image]]})" for image in no_member]
            found.append(f"{len(no_member)} rows have no member: {_more(listed, EXAMPLES)}")
        raise ValueError(f"the table and the zip do not name the same images: {'; '.join(found)}. A row is matched "
                         f"by the member's file name without folders (the first is {names[0]!r} -> "
                         f"{names[0].rpartition('/')[2]!r}); {_columns(table)}")
    return [row_of[n.rpartition("/")[2]] for n in names]


def _png_size(z: ZipFile, member: str, url: str) -> tuple[int, int]:
    """Height and width from the member's PNG header (the IHDR chunk, its first 24 bytes): the start of the
    member is inflated, the image is not decoded."""
    with z.open(member) as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url}::{member} is not a PNG (starts {head[:8]!r}); this snippet takes the height and "
                         "width of the planes from a PNG header")
    width, height = struct.unpack(">II", head[16:24])
    if not width or not height:
        raise ValueError(f"{url}::{member}: the PNG header says {height}x{width} (height x width)")
    return int(height), int(width)


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole, as jpeg-png-zip-rgb-glob opens it."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): the urls are the table (ending .csv) and the zip that holds "
                         "the images") from e


def open_array(src: Source, io: IO) -> Array:
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or len(zips) != 1:
        raise ValueError(f"{NAME} takes two urls, the class table (a url ending .csv) and the zip that holds the "
                         f"images (any other), got {list(src.urls)}")
    table = _read_table(io.fetch(tables[0]), tables[0])
    image_column = _column(table, src.params.get("image_column"), "image_column", "each image's file name")
    class_column = _column(table, src.params.get("class_column"), "class_column", "each image's class")
    ids = _class_ids(table, class_column, src.params.get("classes"))
    with _open_zip(zips[0], io) as z:
        names = _members(z, zips[0], src.params.get("glob"))
        rows = _pair(table, image_column, names, zips[0])
        height, width = _png_size(z, names[0], zips[0])
    return _ClassPlanes(np.array([ids[r] for r in rows], dtype=np.uint8), height, width)
