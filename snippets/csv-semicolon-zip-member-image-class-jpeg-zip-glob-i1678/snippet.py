"""The class a delimited table gives each picture, as a label over the JPEG members of the zip that holds both:
plane k is filled with the class id of picture k.

Such a dataset is one zip with a folder of JPEGs and a table beside them, one row per picture (Zenodo 10715190,
the Carinthia wafer defects: `data.zip` with 4,591 `data/images/<uuid>.jpg` and `data/carinthia.csv`, whose lines
are `image_path;file_name;label`, the label a defect class written as a number 1 to 6). The pictures are read by
jpeg-zip-glob, one member per z plane, the members the glob matches sorted by name as strings. This snippet
presents the table on that grid, zyx uint8: the same members in the same order, and every pixel of plane k the
class id of member k's row.

- The table is a member of one of the urls' zips (`params.table`). Its separator is `params.delimiter`, or the one
  of comma, semicolon, tab and bar that is in the header line and gives every row the header's number of fields.
- A member's row is the one whose `params.image_column` cell is the end of the member's name from a folder
  boundary on: the whole name (`data/images/a.jpg`) or the base name (`a.jpg`). Every member has exactly one row.
- The id is the 1-based position in `params.classes` of the row's `params.class_column` value, compared as text
  (a number is its digits); a value listed in `params.unlabelled` is 0.

The directory of each zip and the table are read when the array is opened; of the pictures only the frame header
of the first member is read, for the height and width. A read of a region touches no file.
"""
import csv
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-semicolon-zip-member-image-class-jpeg-zip-glob-i1678"
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}    # markers without a length: RST0 to RST7 and TEM
HEAD = 1 << 16              # bytes of a member read at a time while its frame header is looked for
DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "bar": "|"}     # the separators that are tried
TABLES = (".csv", ".tsv", ".txt", ".tab", ".dat")   # the members an error offers as tables
LISTED = 40                 # columns, values or folders named in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # member names, cells or rows named in an error
CUT = 60                    # characters of an example cell of a column with many values
MAX_CLASSES = 255           # ids are uint8, and 0 is "no class"
MAX_TABLE = 1 << 26         # bytes of a table this snippet reads whole


class _Table:
    """A delimited table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, delimiter: str, header: list[str], rows: list[list[str]], lines: list[int]
                 ) -> None:
        self.url, self.delimiter, self.header, self.rows, self.lines = url, delimiter, header, rows, lines

    def column(self, index: int, rows: list[int] | None = None) -> list[str]:
        return [row[index] for row in self.rows] if rows is None else [self.rows[k][index] for k in rows]


class _ClassPlanes:
    """The label: one plane per picture, every pixel of plane k the class id of picture k's row. zyx as
    jpeg-zip-glob presents the pictures, yx where the glob chooses one."""

    def __init__(self, ids: np.ndarray, height: int, width: int, members: list[str], classes: list[list[str]]
                 ) -> None:
        self._ids = ids                         # one uint8 per picture, in the order of the planes
        self.axes: str = "zyx" if ids.size > 1 else "yx"
        self.shape: tuple[int, ...] = ((int(ids.size),) if ids.size > 1 else ()) + (height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # neither the table nor a JPEG header has one
        self.access: str = "chunk"              # a box costs what it holds: nothing is fetched or decoded
        self.members = members                  # the picture of each plane, `<zip url>::<member>`
        self.classes = classes                  # the values of each id, from id 1

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[-2:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if "z" not in self.axes:
            return np.full(sides, self._ids[0], dtype=self.dtype)
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _cut(value: str) -> str:
    return repr(value if len(value) <= CUT else value[:CUT] + "...")


def _columns(table: _Table, rows: list[int] | None = None) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples; over
    all rows, or over `rows` (those of the pictures)."""
    out: list[str] = []
    for i, name in enumerate(table.header[:LISTED]):
        counts = Counter(table.column(i, rows))
        if len(counts) <= SHOWN:
            values = _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], LISTED)
            out.append(f"{name!r} ({len(counts)} distinct: {values})")
        else:
            out.append(f"{name!r} ({len(counts)} distinct, e.g. {', '.join(_cut(v) for v in list(counts)[:3])})")
    if len(table.header) > LISTED:
        out.append(f"{len(table.header) - LISTED} more")
    over = (f"the table has {len(table.rows)} rows and" if rows is None else
            f"of the table's {len(table.rows)} rows, the {len(rows)} of the pictures params.glob chooses hold")
    return (f"{over} the columns {', '.join(out)} (split on "
            f"{table.delimiter!r}). params.image_column is the one whose cell is a picture's member name or file "
            "name, params.class_column the one that holds a picture's class")


def _records(text: str, delimiter: str, url: str) -> list[tuple[int, list[str]]]:
    """The table's records split on `delimiter`, each with the line it ends on: quoted fields as the csv module
    reads them, the blanks around a cell dropped, empty lines passed over."""
    out: list[tuple[int, list[str]]] = []
    reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter)
    try:
        for row in reader:
            if row and any(cell.strip() for cell in row):
                out.append((reader.line_num, [cell.strip() for cell in row]))
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not a delimited table ({e})") from e
    return out


def _uneven(records: list[tuple[int, list[str]]]) -> list[tuple[int, int]]:
    """(line, fields) of the rows that have another number of fields than the header."""
    return [(line, len(cells)) for line, cells in records[1:] if len(cells) != len(records[0][1])]


def _split_as(records: list[tuple[int, list[str]]], word: str) -> str:
    """What one separator makes of the table, for an error."""
    header, uneven = records[0][1], _uneven(records)
    rows = ("there are no rows under it" if len(records) < 2 else
            f"every one of the {len(records) - 1} rows has as many fields" if not uneven else
            f"{len(uneven)} of the {len(records) - 1} rows have another number of fields (the first is line "
            f"{uneven[0][0]} with {uneven[0][1]})")
    columns = f"{len(header)} column{'s' if len(header) > 1 else ''}"
    return f"{word} gives {columns} ({_more([repr(h) for h in header], EXAMPLES)}), and {rows}"


def _read_table(data: bytes, url: str, delimiter: object) -> _Table:
    """The table in `data` (UTF-8, a BOM accepted): a header line, then one row per picture. The separator is
    `delimiter` (a name of DELIMITERS or one character), or, left out, the one of DELIMITERS that is in the header
    line and gives the header at least two columns and every row as many fields as the header."""
    words = {v: k for k, v in DELIMITERS.items()}
    asks = ("params.delimiter is the table's separator, one of "
            f"{', '.join(repr(k) for k in DELIMITERS)} or the character itself")
    if delimiter is not None:
        named = DELIMITERS.get(delimiter.strip().lower(), delimiter) if isinstance(delimiter, str) else None
        if not isinstance(named, str) or len(named) != 1 or named in '"\r\n':
            raise ValueError(f"{asks}, got {delimiter!r}")
        delimiter = named
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a table: params.table is the member that holds the rows")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a table this snippet reads") from e
    first = next((line for line in text.splitlines() if line.strip()), None)
    if first is None:
        raise ValueError(f"{url} is empty: not a table with one row per picture")
    tried = {c: _records(text, c, url) for c in ([delimiter] if delimiter else [c for c in words if c in first])}
    fits = [c for c, records in tried.items() if records and len(records[0][1]) > 1 and not _uneven(records)]
    if len(fits) != 1:
        found = "; ".join(_split_as(records, f"{words.get(c, 'the character')} ({c!r})")
                          for c, records in tried.items() if records)
        problem = (f"params.delimiter {delimiter!r} does not split the table into columns" if delimiter else
                   "none of the separators this snippet tries is in the header line" if not tried else
                   "the header line does not say which separator it is")
        raise ValueError(f"{url}: {problem}. The header line is {_cut(first)}{f'; {found}' if found else ''}. "
                         f"{asks}; left out, it is the one of them that is in the header line and gives the "
                         "header several columns and every row as many fields")
    records = tried[fits[0]]
    if len(records) < 2:
        raise ValueError(f"{url} has no rows under its header line {_cut(first)}: not a table with one row per "
                         "picture")
    return _Table(url, fits[0], records[0][1], [cells for _, cells in records[1:]],
                  [line for line, _ in records[1:]])


def _column(table: _Table, name: object, param: str, what: str, rows: list[int] | None = None) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_columns(table, rows)}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of" if not found else f"names {len(found)} columns of"
        raise ValueError(f"params.{param}: {name!r} {problem} {table.url}; {_columns(table, rows)}")
    return found[0]


def _zip_holds(listed: list[list[str]]) -> str:
    """What the zips offer a glob: their folders, each with its files by extension."""
    files = [n for names in listed for n in names]
    kinds = Counter(f"{n.rpartition('/')[0] + '/' if '/' in n else ''}*"
                    f"{'.' + n.rpartition('.')[2] if '.' in n.rpartition('/')[2] else ''}" for n in files)
    return (f"the urls' zips hold {len(files)} files: {_more([f'{k} (x{kinds[k]})' for k in sorted(kinds)], LISTED)}"
            ". params.glob is the pattern that the paired raw's snippet (jpeg-zip-glob) is bound with")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole, as jpeg-zip-glob opens it."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): the urls are the zips that hold the pictures, as the paired "
                         "raw has them; the pictures are chosen by params.glob and the table by params.table"
                         ) from e


def _zip_urls(urls: list[str], io: IO) -> list[str]:
    """The zips the urls name, as jpeg-zip-glob takes them: `<zip url>`, or `<outer zip url>::<inner zip member>`
    (a glob there stands for every inner zip it matches)."""
    out: list[str] = []
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures, as the paired raw's does (at "
                             "most one '::'); the pattern for the pictures inside it goes in params.glob and the "
                             "table's member name in params.table")
        out += io.expand(url)
    if not out:
        raise ValueError(f"{NAME} takes the zip or zips that hold the pictures and the table, as the paired raw "
                         "(jpeg-zip-glob) has them; the binding names no url")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    return out


def _members(zips: list[tuple[ZipFile, str]], listed: list[list[str]], glob: object
             ) -> list[tuple[ZipFile, str, str]]:
    """The members that are the planes, in plane order, as (open zip, its url, member name): as jpeg-zip-glob
    chooses and sorts them (per zip in the urls' order, every member that is no folder and matches the glob, `*`
    crossing `/`, sorted by name as strings)."""
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob is needed, a member name pattern such as 'data/images/*.jpg' (got "
                         f"{glob!r}); {_zip_holds(listed)}")
    files: list[tuple[ZipFile, str, str]] = []
    for (z, url), names in zip(zips, listed):
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_zip_holds(listed)}")
        files += [(z, url, n) for n in matched]
    return files


def _table_member(zips: list[tuple[ZipFile, str]], listed: list[list[str]], name: object
                  ) -> tuple[ZipFile, str, str]:
    """The zip that holds the table and the table's member name: `name` is a member of exactly one zip."""
    offered = [f"{n!r} ({z.getinfo(n).file_size} bytes)" for (z, _), names in zip(zips, listed) for n in names
               if n.lower().endswith(TABLES)]
    offers = (f"the members of the urls' zips that may be tables ({', '.join(TABLES)}) are "
              f"{_more(offered, LISTED)}; {_zip_holds(listed)}")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.table is needed, the member name of the table that holds a row per picture, "
                         f"such as 'data/labels.csv' (got {name!r}); {offers}")
    holders = [(z, url) for (z, url), names in zip(zips, listed) if name.strip() in names]
    if len(holders) != 1:
        problem = "is not a member of" if not holders else f"is a member of {len(holders)} of"
        raise ValueError(f"params.table: {name!r} {problem} the urls' zips (this snippet reads one table); "
                         f"{offers}")
    return holders[0][0], holders[0][1], name.strip()


def _path(cell: str) -> str:
    """A cell of the image column as a path to compare with member names: `\\` read as `/`, a leading `./` or `/`
    dropped."""
    path = cell.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def _join(table: _Table, column: int, names: list[str]) -> list[int]:
    """For each member, in order, the index of its row: the one whose cell in `column` is the end of the member's
    name from a folder boundary on (the whole name, or what follows any `/`). Refused: a member that no row fits,
    one that several rows fit, and a row that fits several members."""
    name = table.header[column]
    rows_of: dict[str, list[int]] = {}
    for k, cell in enumerate(table.column(column)):
        rows_of.setdefault(_path(cell), []).append(k)
    rows_of.pop("", None)                       # an empty cell names no picture
    tails = [repr("/".join(names[0].split("/")[i:])) for i in range(names[0].count("/") + 1)]
    rule = (f"A picture's row is the one whose cell in column {name!r} is the end of its member name from a "
            f"folder boundary on, the whole name or the file name (for the first picture {_more(tails, 4)})")
    rows: list[int] = []
    lost: list[str] = []
    several: list[str] = []
    for n in names:
        parts = n.split("/")
        fits = [k for i in range(len(parts)) for k in rows_of.get("/".join(parts[i:]), [])]
        if not fits:
            lost.append(n)
        elif len(fits) > 1:
            several.append(f"{n!r} (lines {_more([str(table.lines[k]) for k in fits], 3)})")
        rows.append(fits[0] if fits else -1)
    if lost:
        cells = [_cut(v) for v in table.column(column)[:3]]
        raise ValueError(f"{len(lost)} of the {len(names)} pictures that params.glob chooses have no row in "
                         f"{table.url}: {_more([repr(n) for n in lost], EXAMPLES)}. {rule}; the column holds "
                         f"e.g. {', '.join(cells)}. Every plane needs a row: params.image_column is another "
                         f"column, or params.glob is narrowed to the pictures the table names, in the raw as "
                         f"well; {_columns(table)}")
    if several:
        raise ValueError(f"{len(several)} of the {len(names)} pictures that params.glob chooses fit several rows "
                         f"of {table.url}: {_more(several, EXAMPLES)}. {rule}, and this snippet does not choose "
                         f"between two rows; {_columns(table)}")
    shared = [(k, n) for k, n in Counter(rows).items() if n > 1]
    if shared:
        listed = [f"{table.rows[k][column]!r} (line {table.lines[k]}, x{n}: "
                  f"{_more([repr(m) for m, r in zip(names, rows) if r == k], 2)})" for k, n in shared[:EXAMPLES]]
        raise ValueError(f"{len(shared)} rows of {table.url} fit several of the pictures that params.glob "
                         f"chooses: {_more(listed, EXAMPLES)}{' and more' if len(shared) > EXAMPLES else ''}. "
                         f"{rule}, and a row is one picture's: params.image_column is the column with the "
                         f"longer path, or params.glob is narrowed, in the raw as well; {_columns(table)}")
    return rows


def _values(given: object) -> list[str] | None:
    """A list of class column values as text, or None for anything else."""
    if not isinstance(given, (list, tuple)):
        return None
    if not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in given):
        return None
    return [str(v).strip() for v in given]


def _class_ids(table: _Table, column: int, rows: list[int], classes: object, unlabelled: object
               ) -> tuple[list[int], list[list[str]]]:
    """Each picture's class id and the values of each id: the 1-based position in `classes` of the value its row
    has in the class column (an entry that is a list holds several values of one class), 0 for a value in
    `unlabelled`. Refused: a value named twice, and a value of a picture that neither list names."""
    name = table.header[column]
    values = table.column(column, rows)
    counts = Counter(values)
    holds = (f"on the {len(rows)} rows of the pictures params.glob chooses, column {name!r} holds {len(counts)} "
             f"distinct values, each with its pictures: "
             + _more([f"{v!r} (x{counts[v]})" for v in sorted(counts)], LISTED))
    asks = (f"params.classes is the values of column {name!r} in class id order (id = position, from 1; at most "
            f"{MAX_CLASSES}; text as the table writes it, or whole numbers; an entry that is a list holds the "
            "values that are one class), and params.unlabelled the values, if any, whose pictures are 0 (no "
            "class). Together they name every value the pictures have, each once")
    entries = classes if isinstance(classes, (list, tuple)) else None
    groups = [_values(e) if isinstance(e, (list, tuple)) else _values([e]) for e in entries or []]
    none = [] if unlabelled is None else _values(unlabelled)
    if not groups or any(not g for g in groups) or len(groups) > MAX_CLASSES or none is None:
        raise ValueError(f"params.classes is needed (got classes {classes!r}, unlabelled {unlabelled!r}): {asks}; "
                         f"{holds}")
    position: dict[str, int] = {}
    repeated: list[str] = []
    for k, group in enumerate([none, *groups]):
        for value in group:
            if value in position:
                repeated.append(value)
            position[value] = k
    unnamed = sorted(set(counts) - set(position))
    if repeated or unnamed:
        at = {v: table.lines[k] for k, v in zip(reversed(rows), reversed(values))}     # a value's first line
        raise ValueError("params.classes and params.unlabelled do not name the values of the class column: "
                         f"{holds}"
                         f"{f'; named more than once: {repeated[:LISTED]}' if repeated else ''}"
                         + ("; on a picture's row and not named: "
                            + _more([f'{v!r} (x{counts[v]}, first on line {at[v]})' for v in unnamed], LISTED)
                            if unnamed else "")
                         + f". {asks}: a picture whose value is not named has no id, and is never silently 0")
    return [position[v] for v in values], [list(g) for g in groups if g is not None]


def _jpeg_size(z: ZipFile, member: str, url: str) -> tuple[int, int]:
    """(height, width) of a JPEG member from its frame header (SOFn), found by walking the segments before it;
    the member is read in pieces only as far as that header and is not decoded."""
    name = f"{url}::{member}"
    with z.open(member) as f:
        data = bytearray(f.read(HEAD))
        if data[:2] != SOI:
            raise ValueError(f"{name} is not a JPEG (starts {bytes(data[:8])!r}); params.glob must choose the "
                             "pictures only, as the paired raw's glob does, and this snippet takes the height "
                             "and width of the planes from the first of them")
        return _frame_size(f, data, name)


def _frame_size(f: BinaryIO, data: bytearray, name: str) -> tuple[int, int]:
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


def open_array(src: Source, io: IO) -> Array:
    opened = [(_open_zip(u, io), u) for u in _zip_urls(list(src.urls), io)]
    try:
        listed = [[n for n in z.namelist() if not n.endswith("/")] for z, _ in opened]
        holder, holder_url, member = _table_member(opened, listed, src.params.get("table"))
        url = f"{holder_url}::{member}"
        if holder.getinfo(member).file_size > MAX_TABLE:
            raise ValueError(f"{url} is {holder.getinfo(member).file_size} bytes, more than the {MAX_TABLE} of a "
                             "class table this snippet reads whole")
        table = _read_table(holder.read(member), url, src.params.get("delimiter"))  # zipfile checks the CRC
        image_column = _column(table, src.params.get("image_column"), "image_column",
                               "each picture's member name or file name")
        files = _members(opened, listed, src.params.get("glob"))
        names = [n for _, _, n in files]
        rows = _join(table, image_column, names)
        class_column = _column(table, src.params.get("class_column"), "class_column", "each picture's class",
                               rows)
        ids, classes = _class_ids(table, class_column, rows, src.params.get("classes"),
                                  src.params.get("unlabelled"))
        height, width = _jpeg_size(files[0][0], files[0][2], files[0][1])
    finally:
        for z, _ in opened:
            z.close()
    return _ClassPlanes(np.array(ids, dtype=np.uint8), height, width, [f"{u}::{n}" for _, u, n in files], classes)
