"""The class a CSV table gives a case, as a label over the many pictures of that case in a zip: plane k is filled
with the class of the case that picture k belongs to.

Such a dataset is a zip of small patches cut from slides, many patches per case, and a CSV beside it with one row
per case, not per patch (Zenodo 6550925, PatchGastricADC22: `patches_captions.zip` with 262,777
`patches_captions/<case id>_<patch id>.jpg`, and `captions.csv` with the columns `id`, `subtype`, `text` and 991
rows, one per case; a case has 2 to 1,860 patches). The pictures are read by jpeg-png-zip-rgb-glob, zcyx, one
member per z plane, the members the glob matches sorted by name as strings. This snippet presents the table on
that grid, zyx uint8: the same members in the same order, and every pixel of plane k the class id of member k's
row.

- A member's row is the one whose `params.key_column` cell is the member's key, and the key is the one group of
  `params.key_regex`, matched against the member's whole name (`patches_captions/([0-9a-f]{32})_[0-9a-f]+\\.jpg`).
  Many members may share a row; a row is in the table once.
- The id is the 1-based position in `params.classes` of the row's `params.class_column` value; a value listed in
  `params.unlabelled` is 0. Together the two lists are exactly the values the column holds.
- The join is counted whole when the array is opened: members without a row and rows without a member are each
  refused, with their number and examples, unless the binding states that number
  (`params.members_without_row`, whose planes are 0, and `params.rows_without_member`).

The table is fetched whole and the directory of the zip is read when the array is opened; of the pictures only the
frame header of the first member is read, for the height and width. A read of a region touches no file.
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

NAME = "csv-case-class-jpeg-zip-glob-i1626"
PNG = b"\x89PNG\r\n\x1a\n"
SOI = b"\xff\xd8"
# the frame headers SOF0 to SOF15, which hold a JPEG's height and width; 0xC4 (DHT), 0xC8 (JPG) and 0xCC (DAC)
# are other segments
SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
BARE = frozenset(range(0xD0, 0xD8)) | {0x01}    # markers without a length: RST0 to RST7 and TEM
HEAD = 1 << 16              # bytes of a member read at a time while its frame header is looked for
LISTED = 40                 # columns, values or folders named in an error
SHOWN = 12                  # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # member names, keys or rows named in an error
CUT = 60                    # characters of an example cell of a column with many values
MAX_CLASSES = 255           # ids are uint8, and 0 is "no class"
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole


class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.header, self.rows, self.lines = url, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


class _ClassPlanes:
    """The label: zyx, one plane per picture, every pixel of plane k the class id of picture k's row."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                         # one uint8 per picture, in the order of the planes
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # neither the table nor a JPEG header has one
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
            "one whose cell is in the names of a row's members (a case id), params.class_column the one that "
            "holds a row's class")


def _read_table(path: Path, url: str) -> _Table:
    """The CSV at `path` (comma separated, quoted fields as the csv module reads them, UTF-8, a BOM accepted): a
    header line, then one row per case. Names and cells lose the blanks around them. Empty lines are passed over;
    a row with another number of fields than the header raises."""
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
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per case")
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
            ". params.glob is the pattern that the paired raw's snippet (jpeg-png-zip-rgb-glob) is bound with")


def _open_zip(url: str, io: IO) -> ZipFile:
    """The zip at `url`, read by range when it can be, else staged whole, as jpeg-png-zip-rgb-glob opens it."""
    try:
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}): the urls are the table (ending .csv) and the zip that holds "
                         "the pictures, and the pattern for the pictures inside it goes in params.glob") from e


def _members(zips: list[tuple[ZipFile, str]], glob: object, count: object) -> list[tuple[ZipFile, str, str]]:
    """The members that are the planes, in plane order, as (open zip, its url, member name): as
    jpeg-png-zip-rgb-glob chooses and sorts them (per zip in the urls' order, every member that is no folder and
    matches the glob, `*` crossing `/`, sorted by name as strings)."""
    listed = [[n for n in z.namelist() if not n.endswith("/")] for z, _ in zips]
    offers = _zip_holds([n for names in listed for n in names])
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.glob is needed, a member name pattern such as 'patches/*.jpg' (got {glob!r}); "
                         f"{offers}")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, the paired raw's count, got {count!r}")
    files: list[tuple[ZipFile, str, str]] = []
    for (z, url), names in zip(zips, listed):
        matched = sorted(n for n in names if fnmatchcase(n, glob))
        if not matched:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {offers}")
        files += [(z, url, n) for n in matched]
    if count is not None and count != len(files):
        raise ValueError(f"params.count is {count}, but the urls and params.glob {glob!r} choose {len(files)} "
                         f"members; {offers}")
    return files


def _keys(names: list[str], regex: object, table: _Table, column: int) -> list[str]:
    """Each member's key: the one group of `regex`, which must match the whole name of every member."""
    cells = table.column(column)
    offers = (f"the first members are {_more([repr(n) for n in names], 3)}, and column {table.header[column]!r} "
              f"holds e.g. {', '.join(_cut(v) for v in cells[:3])}")
    asks = ("a regular expression that matches a member's whole name, folders included, with one group around "
            "the part that is its row's cell in the key column, such as 'patches/([0-9a-f]+)_[^/]*\\.jpg'")
    if not isinstance(regex, str) or not regex:
        raise ValueError(f"params.key_regex is needed, {asks} (got {regex!r}); {offers}")
    try:
        pattern = re.compile(regex)
    except re.error as e:
        raise ValueError(f"params.key_regex {regex!r} is not a regular expression ({e}); it is {asks}; "
                         f"{offers}") from e
    if pattern.groups != 1:
        raise ValueError(f"params.key_regex {regex!r} has {pattern.groups} groups, and it is {asks}: write any "
                         f"other bracket as (?:...); {offers}")
    keys: list[str] = []
    unmatched: list[str] = []
    for n in names:
        m = pattern.fullmatch(n)
        if m is None or m[1] is None:
            unmatched.append(n)
        else:
            keys.append(m[1].strip())
    if unmatched:
        raise ValueError(f"params.key_regex {regex!r} does not match {len(unmatched)} of the {len(names)} members "
                         f"that params.glob chooses: {_more([repr(n) for n in unmatched], EXAMPLES)}. Every plane "
                         f"needs a key: it is {asks}, or params.glob is narrowed to the members that have one, in "
                         f"the raw as well; {offers}")
    return keys


def _whole(value: object, param: str, what: str) -> int:
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"params.{param} is the number of {what}, a whole number from 0 (0 when left out), got "
                         f"{value!r}")
    return value


def _join(table: _Table, column: int, names: list[str], keys: list[str], regex: object, params: dict
          ) -> tuple[list[int], list[int]]:
    """For each member, in order, the index of its row or -1 for a member without one, and the number of members
    each row has. Refused: a key that two rows hold, and a number of members without a row or of rows without a
    member that is not the one the binding states (0 when it states none)."""
    name = table.header[column]
    allow_members = _whole(params.get("members_without_row"), "members_without_row",
                           "members whose key no row holds")
    allow_rows = _whole(params.get("rows_without_member"), "rows_without_member",
                        "rows whose key no member has")
    row_of: dict[str, int] = {}
    again: dict[str, list[int]] = {}            # a key that several rows hold: the lines of all of them
    for k, key in enumerate(table.column(column)):
        if key in row_of:
            again.setdefault(key, [table.lines[row_of[key]]]).append(table.lines[k])
        row_of.setdefault(key, k)
    if again:
        twice = [f"{key!r} (x{len(at)}: lines {_more([str(n) for n in at], 3)})" for key, at in again.items()]
        raise ValueError(f"column {name!r} of {table.url} holds {len(again)} keys more than once: "
                         f"{_more(twice, EXAMPLES)}. A key has one row, and this snippet does not choose between "
                         f"two; {_columns(table)}")
    rows = [row_of.get(key, -1) for key in keys]
    members = Counter(rows)
    lost = Counter(key for key, r in zip(keys, rows) if r < 0)      # keys of members without a row
    unused = [k for k in range(len(table.rows)) if k not in members]
    rule = (f"A member's key is the group of params.key_regex {regex!r} in its name (the first is {names[0]!r} -> "
            f"{keys[0]!r}), and its row the one that holds the key in column {name!r}")
    counted = (f"{len(names)} members have {len(set(keys))} keys and the table has {len(row_of)} rows: "
               f"{len(names) - sum(lost.values())} members have a row, {sum(lost.values())} have none; "
               f"{len(row_of) - len(unused)} rows have members, {len(unused)} have none")
    if sum(lost.values()) != allow_members:
        first = dict(zip(reversed(keys), reversed(names)))          # a key's first member
        listed = [f"{key!r} (x{n}, e.g. {first[key]!r})" for key, n in lost.items()]
        raise ValueError(f"{sum(lost.values())} members have no row, and params.members_without_row says "
                         f"{allow_members}: {counted}. The {len(lost)} keys that no row holds, with their members: "
                         f"{_more(listed, EXAMPLES)}. {rule}. Where these members are truly without a class, "
                         f"params.members_without_row: {sum(lost.values())} keeps them as planes of 0 (give the "
                         f"reason); otherwise the key column or the regex is not the right one; {_columns(table)}")
    if len(unused) != allow_rows:
        listed = [f"{table.rows[k][column]!r} (line {table.lines[k]})" for k in unused]
        raise ValueError(f"{len(unused)} rows have no member, and params.rows_without_member says {allow_rows}: "
                         f"{counted}. The rows without a member: {_more(listed, EXAMPLES)}. {rule}. Where the "
                         f"pictures of these rows are truly not in the urls' zips, params.rows_without_member: "
                         f"{len(unused)} passes them over (give the reason); otherwise the urls, the glob, the key "
                         f"column or the regex is not the right one; {_columns(table)}")
    return rows, [members.get(k, 0) for k in range(len(table.rows))]


def _values(given: object) -> list[str] | None:
    """A list of class column values as text, or None for anything else."""
    if not isinstance(given, (list, tuple)):
        return None
    if not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in given):
        return None
    return [str(v).strip() for v in given]


def _class_ids(table: _Table, column: int, per_row: list[int], classes: object, unlabelled: object) -> list[int]:
    """Each row's class id: the 1-based position in `classes` of the row's value in the class column (an entry
    that is a list holds several values of one class), 0 for a value in `unlabelled`. Refused: lists that are not
    exactly the values the column holds, each once."""
    name = table.header[column]
    values = table.column(column)
    n_rows = Counter(values)
    n_members: Counter[str] = Counter()
    for value, n in zip(values, per_row):
        n_members[value] += n
    holds = (f"column {name!r} holds {len(n_rows)} distinct values, each with its rows and their members: "
             + _more([f"{v!r} ({n_rows[v]} rows, {n_members[v]} members)" for v in sorted(n_rows)], LISTED))
    asks = (f"params.classes is the values of column {name!r} in class id order (id = position, from 1; at most "
            f"{MAX_CLASSES}; an entry that is a list holds the values that are one class), and params.unlabelled "
            "the values, if any, whose members are 0 (no class). Together they name exactly the column's values, "
            "each once")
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
    unnamed = sorted(set(n_rows) - set(position))
    absent = [v for v in position if v not in n_rows]
    if repeated or unnamed or absent:
        raise ValueError("params.classes and params.unlabelled are not the values of the class column: "
                         f"{holds}"
                         f"{f'; named more than once: {repeated[:LISTED]}' if repeated else ''}"
                         f"{f'; in the column and not named: {unnamed[:LISTED]}' if unnamed else ''}"
                         f"{f'; named and on no row: {absent[:LISTED]}' if absent else ''}. {asks}: a row whose "
                         "value is not named has no id, and a value that no row has is not confirmed by the file")
    return [position[v] for v in values]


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


def _picture_size(z: ZipFile, member: str, url: str) -> tuple[int, int]:
    """Height and width of a member from its header, a JPEG's frame header or a PNG's IHDR (the paired raw reads
    either, by the first bytes): the start of the member is read, the picture is not decoded."""
    name = f"{url}::{member}"
    with z.open(member) as f:
        start = f.read(HEAD)
        if start[:2] == SOI:
            return _jpeg_size(f, start, name)
    if start[:8] == PNG and len(start) >= 24 and start[12:16] == b"IHDR":
        width, height = struct.unpack(">II", start[16:24])
        if not width or not height:
            raise ValueError(f"{name}: the PNG header says {height}x{width} (height x width)")
        return int(height), int(width)
    raise ValueError(f"{name} is neither a JPEG nor a PNG (starts {start[:8]!r}); this snippet takes the height "
                     "and width of the planes from the header of the first member that params.glob chooses")


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path ends .csv (a query and a trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(".csv")


def _zip_urls(urls: list[str], io: IO) -> list[str]:
    """The zips the urls name, as jpeg-png-zip-rgb-glob takes them: `<zip url>`, or `<outer zip url>::<inner zip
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
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or not zips:
        raise ValueError(f"{NAME} takes the class table (one url ending .csv) and the zip or zips that hold the "
                         f"pictures (every other url, as the paired raw has them), got {list(src.urls)}")
    table = _read_table(io.fetch(tables[0]), tables[0])
    key_column = _column(table, src.params.get("key_column"), "key_column",
                         "the key that is in the names of a row's members (a case id)")
    class_column = _column(table, src.params.get("class_column"), "class_column", "each row's class")
    opened = [(_open_zip(u, io), u) for u in _zip_urls(zips, io)]
    try:
        files = _members(opened, src.params.get("glob"), src.params.get("count"))
        names = [n for _, _, n in files]
        regex = src.params.get("key_regex")
        keys = _keys(names, regex, table, key_column)
        rows, per_row = _join(table, key_column, names, keys, regex, src.params)
        ids = _class_ids(table, class_column, per_row, src.params.get("classes"), src.params.get("unlabelled"))
        height, width = _picture_size(files[0][0], files[0][2], files[0][1])
    finally:
        for z, _ in opened:
            z.close()
    plane_ids = np.array([ids[r] if r >= 0 else 0 for r in rows], dtype=np.uint8)
    return _ClassPlanes(plane_ids, height, width)
