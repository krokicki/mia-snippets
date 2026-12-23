"""The per-image class column of a CSV table as a label over PNG files that lie one per file in HTTP directories
(or in a zip, or are listed one by one): plane k is filled with the class of the file that is plane k.

Such a dataset is a set of small image patches, one PNG per patch, in one or more HTTP directories, and one CSV
with a row per patch: a column that holds the patch's file name and a column that holds its class as text (IDR
idr0042: `Image Name` = `33381_0_fal_10_0.png`, `Characteristics [Diagnosis]` = `chronic heart failure`, 2,299
rows for the PNGs of three directories that are bound as two arrays). The images are read by image-tiles-glob-i403,
one file per z plane. This snippet is its label-only companion and presents the table on that grid, zyx uint8:

- the files: every url that is not the table, expanded with `io.expand` and joined in binding order, less the
  files `params.exclude` names, exactly as image-tiles-glob-i403 does it, so given the raw's urls in the raw's
  order (and the raw's `exclude`) plane k here is the file that is plane k there. One file gives `yx`, as there.
- the rows: all of the table's, or with `params.rows_where` those that have the values it names. A file's row is
  the one whose `params.image_column` cell is the file's name, its last path component.
- the values: every pixel of plane k is the 1-based position in `params.classes` of the `params.class_column`
  cell of file k's row.

Refused, each with what the files hold: a file without a row, two rows for one file, two files of one name, a row
without a file beyond the `params.rows_without_image` the binding states (0 by default), and a class of a file
that `classes` does not name. A class that `classes` names and no file of the array has is allowed, as long as
the column holds it on some row of the table: one table may serve several arrays.

The table is fetched whole and the globs are expanded when the array is opened; of the images only the PNG header
of the first file is read, for the height and width. A read of a region touches no file.
"""
import csv
import difflib
import json
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-image-class-png-dir-glob-i1722"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 24                   # a PNG's signature (8), the IHDR chunk's length and type (8), width and height (8)
TABLE_ENDS = (".csv", ".tsv")
SEPARATORS = {",": "','", ";": "';'", "\t": "a tab"}
HEX = "0123456789abcdefABCDEF"
LISTED = 40                 # columns or values named in an error that does not name them all
FEW = 20                    # a column with at most this many distinct values is listed with all of them
EXAMPLES = 8                # files or rows named in an error
CUT = 80                    # characters of a cell shown in an error
MAX_CLASSES = 255           # ids are uint8, 0 is never a class
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole


class _Table:
    """A table as text: the header's names, and each data row with the line it starts on."""

    def __init__(self, url: str, header: list[str], rows: list[list[str]], lines: list[int],
                 separator: str) -> None:
        self.url, self.header, self.rows, self.lines, self.separator = url, header, rows, lines, separator

    def column(self, index: int, rows: list[int] | None = None) -> list[str]:
        return [row[index] for row in self.rows] if rows is None else [self.rows[r][index] for r in rows]


class _ClassPlanes:
    """The label: one plane per file, every pixel of plane k the class id of file k; no z axis for one file."""

    def __init__(self, ids: np.ndarray, height: int, width: int) -> None:
        self._ids = ids                         # one uint8 per file, in the order of the planes
        self._plane = (height, width)
        stacked = ids.size > 1                  # image-tiles-glob-i403 has no z axis for a single file
        self.axes: str = "zyx" if stacked else "yx"
        self.shape: tuple[int, ...] = ((int(ids.size),) if stacked else ()) + self._plane
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None      # neither a class table nor the raw's reader has one
        self.access: str = "chunk"              # a box costs what it holds: nothing is fetched or decoded

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self._plane):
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


# ---- what an error says

def _show(value: str) -> str:
    """A cell or name as an error shows it: quoted, cut when long."""
    return repr(value if len(value) <= CUT else value[:CUT] + "...")


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str], limit: int = LISTED) -> str:
    """The distinct values with the rows that have each."""
    counts = Counter(values)
    return _more([f"{_show(v)} (x{counts[v]})" for v in sorted(counts)], limit)


def _columns(table: _Table) -> str:
    """What the table offers: each column, with its values and their rows when they are few, else examples."""
    out: list[str] = []
    for i, name in enumerate(table.header[:LISTED]):
        values = table.column(i)
        distinct = len(set(values))
        if distinct <= FEW:
            out.append(f"{_show(name)} ({distinct} distinct: {_counts(values)})")
        else:
            first = list(dict.fromkeys(values))[:3]
            out.append(f"{_show(name)} ({distinct} distinct, e.g. {', '.join(_show(v) for v in first)})")
    rest = f" and {len(table.header) - LISTED} more columns" if len(table.header) > LISTED else ""
    return f"{table.url} has {len(table.rows)} rows and {len(table.header)} columns: {'; '.join(out)}{rest}"


def _naming(table: _Table, names: list[str]) -> str:
    """The columns whose cells are file names of the array, with how many of the files each names."""
    wanted = set(names)
    found = [(len(wanted & set(table.column(i))), name) for i, name in enumerate(table.header)]
    hits = [f"{_show(name)} names {n} of the {len(wanted)} files" for n, name in found if n]
    if hits:
        return f"Of the table's columns, {_more(hits, LISTED)}"
    return (f"No column of the table holds a file's name (the first file is {_show(names[0])}); a row is matched "
            "by the file's last path component, its extension included")


# ---- the files

def _split(url: str) -> tuple[str, str | None]:
    """A url as (file or container, zip member or glob after `::`, None without one)."""
    i = url.find("::", url.find("://") + 3)
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _unquote(name: str) -> str:
    """A name with its percent escapes decoded as UTF-8 (a directory index spells its names encoded); the name as
    it stands when the escapes are not UTF-8."""
    parts = name.split("%")
    if len(parts) == 1:
        return name
    out = bytearray(parts[0].encode("utf-8"))
    for part in parts[1:]:
        if len(part) >= 2 and part[0] in HEX and part[1] in HEX:
            out.append(int(part[:2], 16))
            out += part[2:].encode("utf-8")
        else:
            out += b"%" + part.encode("utf-8")
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return name


def _file_name(url: str) -> str:
    """What `image_column` is matched against: the file's last path component. A plain url loses its query and
    its percent escapes; a zip member's name is taken as the zip spells it."""
    plain, member = _split(url)
    if member is not None:
        return member.rsplit("/", 1)[-1]
    return _unquote(plain.partition("#")[0].partition("?")[0].rsplit("/", 1)[-1])


def _names(url: str) -> tuple[str, ...]:
    """What `exclude` is matched against, as image-tiles-glob-i403 has it: the file's name (its last path
    component, as the url spells it) and, for a zip member, its whole member path."""
    plain, member = _split(url)
    path = plain if member is None else member
    name = path.rsplit("/", 1)[-1]
    return (name,) if member is None or name == path else (name, path)


def _expand(urls: list[str], io: IO, exclude: list[str]) -> list[str]:
    """The files that are the planes, in plane order, as image-tiles-glob-i403 expands its urls: each glob url
    (`<dir>/::<glob>`, `<zip>::<glob>`) becomes its matching files, sorted by name; other urls pass through;
    binding order is kept across urls; the files a pattern of `exclude` names are then dropped."""
    out = [u for url in urls for u in io.expand(url)]
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    if not exclude:
        return out
    names = [_names(u) for u in out]
    unused = [p for p in exclude if not any(fnmatchcase(n, p) for ns in names for n in ns)]
    if unused:
        every = [ns[-1] for ns in names]
        near = {p: difflib.get_close_matches(p, every, n=5) for p in unused}
        shown = every if len(every) <= 12 else every[:8] + ["..."] + every[-2:]
        raise ValueError(f"params.exclude: {unused} match(es) no file of the urls. A pattern is matched (fnmatch, "
                         "case-sensitive) against a file's name and, for a zip member, its whole member path. "
                         f"Nearest names: {near}. The urls stand for {len(every)} file(s): {shown}")
    kept = [u for u, ns in zip(out, names) if not any(fnmatchcase(n, p) for p in exclude for n in ns)]
    if not kept:
        raise ValueError(f"params.exclude {exclude} drops all {len(out)} file(s) of the urls")
    return kept


def _png_size(io: IO, url: str) -> tuple[int, int]:
    """Height and width from the file's PNG header (the IHDR chunk, in its first 24 bytes); no pixel is decoded."""
    try:
        with io.open(url) as fh:
            head = fh.read(HEAD)
    except NeedsFetch:                      # a deflated zip member, a server without Range
        with io.fetch(url).open("rb") as fh:
            head = fh.read(HEAD)
    if len(head) < HEAD or head[:8] != PNG or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG (it starts {head[:8]!r}); {NAME} takes the height and width of its "
                         "planes from the PNG header of the first file of its urls")
    width, height = struct.unpack(">II", head[16:24])
    if not width or not height:
        raise ValueError(f"{url}: the PNG header says {height} x {width} (height x width)")
    return int(height), int(width)


# ---- the table

def _is_table(url: str) -> bool:
    """Whether the url names the table: its path, or its zip member, ends .csv or .tsv (a query and a trailing
    /content left out). A glob is never the table."""
    plain, member = _split(url)
    if member is not None:
        return member.lower().endswith(TABLE_ENDS) and not any(ch in member for ch in "*?[")
    return plain.partition("#")[0].partition("?")[0].lower().removesuffix("/content").endswith(TABLE_ENDS)


def _separator(text: str) -> str:
    """The separator of the table: of ',', ';' and a tab the one its first line with text holds most often (a
    comma when it holds none of them)."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    return max(SEPARATORS, key=lambda s: first.count(s))    # the first of equals: ','


def _read_table(path: Path, url: str) -> _Table:
    """The table at `path` (UTF-8, a BOM accepted; fields separated by ',', ';' or a tab, quoted as CSV quotes
    them): a header line, then one row per image. Names and cells lose the blanks around them. Empty lines are
    passed over; a row with another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table "
                         f"{NAME} reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04" or data[:8] == PNG:
        raise ValueError(f"{url} is a {'zip' if data[:2] == b'PK' else 'PNG'}, not a table: the urls are the image "
                         "files (or globs over them) and one table, a url whose path ends .csv or .tsv")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a table {NAME} reads") from e
    separator = _separator(text)
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""), delimiter=separator)
    at = 1                                      # the line the next row starts on
    try:
        for row in reader:
            start, at = at, reader.line_num + 1
            if not row or not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {start}: {len(cells)} fields, but the header names {len(header)} "
                                 f"columns ({_more([_show(h) for h in header], LISTED)}); fields are separated "
                                 f"by {SEPARATORS[separator]}")
            else:
                rows.append(cells)
                lines.append(start)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not a table separated by {SEPARATORS[separator]} "
                         f"({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per image")
    return _Table(url, header, rows, lines, separator)


def _column(table: _Table, name: object, param: str, what: str, offer: str) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}). "
                         f"{offer}")
    found = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(found) != 1:
        problem = "is not a column of the table" if not found else f"names {len(found)} columns of the table"
        near = difflib.get_close_matches(name.strip(), table.header, n=3)
        raise ValueError(f"params.{param}: {name!r} {problem}{f' (nearest: {near})' if near and not found else ''}. "
                         f"{offer}")
    return found[0]


def _rows_where(table: _Table, where: object) -> list[int]:
    """The rows `rows_where` keeps: those that have, in each column it names, the value or one of the values
    given. Every row without it."""
    if where is None:
        return list(range(len(table.rows)))
    asked = ("params.rows_where is a mapping of a column of the table to the value the array's rows have there, "
             "or to a list of such values, as text (quote a number), e.g. {'Dataset Name': 'training'}")
    if not isinstance(where, dict) or not where:
        raise ValueError(f"{asked} (got {where!r}). {_columns(table)}")
    keep = [True] * len(table.rows)
    for name, wanted in where.items():
        column = _column(table, name, "rows_where", "the values that choose the array's rows",
                         f"{asked}. {_columns(table)}")
        values = wanted if isinstance(wanted, list) else [wanted]
        if not values or not all(isinstance(v, (str, int)) and not isinstance(v, bool) for v in values):
            raise ValueError(f"params.rows_where: {name!r}: {wanted!r} is not a text or a list of texts (quote a "
                             "value that YAML would read as a number with a fraction, as true or as false). "
                             f"{asked}")
        texts = {str(v).strip() for v in values}
        cells = table.column(column)
        absent = sorted(texts - set(cells))
        if absent:
            raise ValueError(f"params.rows_where: {name!r}: no row has {_more([_show(v) for v in absent], LISTED)}; "
                             f"the column holds {len(set(cells))} distinct values: {_counts(cells)}")
        keep = [k and cell in texts for k, cell in zip(keep, cells)]
    rows = [r for r, k in enumerate(keep) if k]
    if not rows:
        raise ValueError(f"params.rows_where {where!r} keeps no row: no row has all of these values. "
                         f"{_columns(table)}")
    return rows


def _telling(table: _Table, image_column: int, with_file: list[int], without: list[int]) -> str:
    """The `rows_where` that would keep the rows with a file and no row without one, for every column of few
    values (but the one that names the files) that tells the two apart."""
    hints: list[str] = []
    for i, name in enumerate(table.header):
        have, lack = set(table.column(i, with_file)), set(table.column(i, without))
        if i != image_column and have and len(have) + len(lack) <= FEW and not have & lack:
            values = sorted(have)
            hints.append(f"rows_where: {json.dumps({name: values[0] if len(values) == 1 else values})} (the rows "
                         f"without a file have {_counts(table.column(i, without), 5)})")
    if not hints:
        return ("No column of few values tells the rows with a file from those without, so state their number: "
                f"rows_without_image: {len(without)}")
    return (f"A table that also lists the images of another array is bound with the rows that are this array's: "
            f"{_more(hints, 5)}; or with their number, rows_without_image: {len(without)}")


def _pair(table: _Table, column: int, rows: list[int], where: object, files: list[str], strays: int) -> list[int]:
    """For each file, in plane order, the index of its row: the one of `rows` whose image column equals the file's
    name. Refused: two files with one name, a file without a row, two rows for one file, and rows without a file
    when they do not number `strays`."""
    name = table.header[column]
    names = [_file_name(u) for u in files]
    url_of: dict[str, str] = {}
    for n, u in zip(names, files):
        if n in url_of:
            raise ValueError(f"two files of the urls have the name {_show(n)} ({url_of[n]} and {u}), so column "
                             f"{_show(name)} cannot tell them apart: a row is matched by the file's last path "
                             "component. Bind the directories as arrays of their own")
        url_of[n] = u
    kept = set(rows)
    rows_of: dict[str, list[int]] = {}          # the rows of the array that name a file, per name
    dropped: dict[str, list[int]] = {}          # the rows `rows_where` leaves out that name a file
    without: list[int] = []
    for r, cell in enumerate(table.column(column)):
        if cell not in url_of:
            if r in kept:
                without.append(r)
        else:
            (rows_of if r in kept else dropped).setdefault(cell, []).append(r)
    filtered = f" that params.rows_where {where!r} keeps" if where is not None else ""
    count = (f"The urls stand for {len(files)} files and column {_show(name)} names {len(rows_of)} of them on the "
             f"{len(rows)} rows{filtered}")
    no_row = [n for n in names if n not in rows_of]
    if no_row:
        shown = [f"{_show(n)}" + (f" (line {table.lines[dropped[n][0]]} names it, and rows_where leaves that row "
                                  "out)" if n in dropped else "") for n in no_row]
        raise ValueError(f"{len(no_row)} of the {len(files)} files have no row: {_more(shown, EXAMPLES)}. {count}. "
                         f"A row is matched by the file's last path component (the first file is {files[0]} -> "
                         f"{_show(names[0])}), and a file without a row has no class. {_naming(table, names)}")
    twice = {n: at for n, at in rows_of.items() if len(at) > 1}
    if twice:
        shown = [f"{_show(n)} (x{len(at)}: lines {_more([str(table.lines[r]) for r in at], 3)})"
                 for n, at in twice.items()]
        raise ValueError(f"column {_show(name)} names {len(twice)} of the files on more than one row{filtered}: "
                         f"{_more(shown, EXAMPLES)}. A file has one row, and {NAME} does not choose between two: "
                         "params.rows_where keeps the rows of one array where a column tells them apart. "
                         f"{_columns(table)}")
    if len(without) != strays:
        shown = [f"{_show(table.rows[r][column])} (line {table.lines[r]})" for r in without]
        hint = _telling(table, column, [rows_of[n][0] for n in names], without) if without else (
            "Every row has a file: leave params.rows_without_image out")
        raise ValueError(f"{len(without)} rows{filtered} name no file of the urls, and params.rows_without_image "
                         f"is {strays}: {_more(shown, EXAMPLES)}. {count}. {hint}")
    return [rows_of[n][0] for n in names]


def _class_ids(table: _Table, column: int, classes: object, rows: list[int], files: list[str]) -> list[int]:
    """Each file's class id: the 1-based position in `classes` of its row's value in the class column. Refused: a
    list that does not name the class of every file, or names one that the column does not hold on any row."""
    name = table.header[column]
    mine = table.column(column, rows)
    every = table.column(column)
    distinct = sorted(set(every))
    if len(distinct) > MAX_CLASSES:
        raise ValueError(f"params.class_column: {_show(name)} holds {len(distinct)} distinct values (e.g. "
                         f"{', '.join(_show(v) for v in distinct[:3])}), more than the {MAX_CLASSES} classes of a "
                         f"uint8 label: not a class column. {_columns(table)}")
    ready = json.dumps([v for v in distinct if v])
    holds = (f"On the rows of the array's {len(files)} files, column {_show(name)} holds {_counts(mine, MAX_CLASSES)}"
             f"; on all {len(every)} rows of the table: {_counts(every, MAX_CLASSES)}. Every value of the column, "
             f"sorted as text: classes: {ready}")
    named = [str(c).strip() if isinstance(c, (str, int)) and not isinstance(c, bool) else None
             for c in (classes if isinstance(classes, list) else [None])]
    if not named or None in named or "" in named or len(set(named)) != len(named) or len(named) > MAX_CLASSES:
        raise ValueError(f"params.classes is needed, the values of column {_show(name)} in class id order (a list "
                         f"of texts; id = position, from 1; each once, at most {MAX_CLASSES}; got {classes!r}). "
                         f"{holds}. The order is the record's class order; give one list to every label bound "
                         "to the table, so that an id means one class in all of them")
    position = {c: k + 1 for k, c in enumerate(named)}
    unnamed = sorted(set(mine) - set(position))
    unknown = [c for c in named if c not in distinct]
    if unnamed or unknown:
        found: list[str] = []
        if unnamed:
            at = next(k for k, v in enumerate(mine) if v == unnamed[0])
            empty = " (an empty cell is no class)" if "" in unnamed else ""
            found.append(f"not named and the class of a file: {_more([_show(v) for v in unnamed], LISTED)}{empty}, "
                         f"e.g. of {_show(_file_name(files[at]))} (line {table.lines[rows[at]]})")
        if unknown:
            found.append(f"named and on no row of the table: {_more([_show(v) for v in unknown], LISTED)}")
        raise ValueError(f"params.classes {named} does not fit column {_show(name)}: {'; '.join(found)}. {holds}. "
                         "Every file's class must be named; a class that no file of this array has may be named "
                         "when the table holds it on another row")
    return [position[v] for v in mine]


def _exclude(value: object) -> list[str]:
    if value is None:
        return []
    if not (isinstance(value, list) and value and all(isinstance(p, str) and p for p in value)):
        raise ValueError("params.exclude must be a list of file names or globs over file names, the paired raw's "
                         f"exclude (image-tiles-glob-i403), e.g. ['33381_0_fal_10_0.png'], got {value!r}")
    return value


def _strays(value: object) -> int:
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("params.rows_without_image is the number of the table's rows that name no file of the "
                         f"urls, a whole number from 0, got {value!r}")
    return value


def open_array(src: Source, io: IO) -> Array:
    tables = [u for u in src.urls if _is_table(u)]
    images = [u for u in src.urls if not _is_table(u)]
    if len(tables) != 1 or not images:
        raise ValueError(f"{NAME} takes the urls of its paired raw (image-tiles-glob-i403: files, or globs over an "
                         "HTTP directory or a zip, in the raw's order) and one class table, a url whose path ends "
                         f".csv or .tsv; got {len(tables)} table(s) and {len(images)} other url(s): {list(src.urls)}")
    p = src.params
    exclude, strays = _exclude(p.get("exclude")), _strays(p.get("rows_without_image"))
    files = _expand(images, io, exclude)
    table = _read_table(io.fetch(tables[0]), tables[0])
    names = [_file_name(u) for u in files]
    image_column = _column(table, p.get("image_column"), "image_column", "each image's file name",
                           f"{_naming(table, names)}. {_columns(table)}")
    where = p.get("rows_where")
    rows = _pair(table, image_column, _rows_where(table, where), where, files, strays)
    class_column = _column(table, p.get("class_column"), "class_column", "each image's class as text",
                           "The class column is one of those with few distinct values; which of several is the "
                           f"label is the record's to say. {_columns(table)}")
    ids = _class_ids(table, class_column, p.get("classes"), rows, files)
    height, width = _png_size(io, files[0])
    return _ClassPlanes(np.array(ids, dtype=np.uint8), height, width)
