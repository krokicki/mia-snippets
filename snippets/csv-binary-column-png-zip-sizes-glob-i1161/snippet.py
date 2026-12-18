"""One 0/1 column of a per-picture table as a binary label over pictures of differing height and width that are
members of a zip, on the planes of jpeg-png-zip-sizes-glob-i565: plane k is 1 on the pixels picture k occupies
where the table's row of picture k holds 1 in `params.column`, and 0 everywhere else (zyx, uint8).

Such a dataset is a zip of patches whose only annotation is a multi-label table: one row per patch, a column
with the patch's id and one column of 0 or 1 per class, several of them set in a row (Zenodo 15307021:
`colon_batch_12.zip` with 1,000 `<id>_cell_<a>_<b>_<c>_<d>.png` and `colon_annotations_batch_12.csv` with
`patch image id` and 44 tissue types). Several 0/1 columns are not one class id per picture, so each column is
one binary array: a binding lists this snippet once per column it presents.

The pictures are read by jpeg-png-zip-sizes-glob-i565, and this snippet chooses, orders and places them as that
one does: the members `params.glob` matches, sorted by name as strings within a zip, the zips in url order;
with `params.size` the pictures of exactly that size, each plane its picture; with `params.canvas` every
picture, each in the centre of a plane of that size (rows (H - h) // 2 to + h, columns (W - w) // 2 to + w)
with 0 around it, which is fill and has no label.

A row belongs to the picture whose id it holds in `params.id_column`. A picture's id is in its file name:
`params.id_pattern` is a regular expression that matches the whole file name (without folders) and whose one
group is the id ('(\\d+)_cell_.*' gives '45563_cell_6_2_6_2.png' the id '45563'). The pictures the glob matches
and the rows of the tables must be the same set of ids, each once: a picture without a row, a row without a
picture, two rows or two pictures of one id, and a cell of the column that is not 0 or 1 are refused with what
the files hold.

With `canvas`, open reads the zips' directories and the tables and no picture; `read` reads the header of the
picture of a plane whose value is 1 (where it lies decides which pixels are 1) and nothing of a plane whose
value is 0. With `size`, or with neither, open reads the header of every matched picture, as the raw's snippet
does. No pixel is ever decoded.
"""
import csv
import re
import struct
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-binary-column-png-zip-sizes-glob-i1161"
RAW = "jpeg-png-zip-sizes-glob-i565"    # the snippet that reads the pictures on the same planes
PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
HEAD = 1 << 16              # bytes of a JPEG read first when only its header is wanted
TABLE_ENDS = (".csv", ".tsv")
SEPARATORS = {",": "','", ";": "';'", "\t": "a tab"}
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
SIZES = 12                  # sizes an error lists
FOLDERS = 12                # folders an error lists
COLUMNS = 80                # columns an error lists
EXAMPLES = 8                # pictures, rows or cells named in an error
CUT = 60                    # characters of a cell or name shown in an error
NUMBER = re.compile(r"\d+")

Size = tuple[int, int]      # (height, width)


class _Picture:
    """One member that the glob matches: its zip, its member name, the name errors call it by, and its id."""

    def __init__(self, z: ZipFile, url: str, member: str) -> None:
        self.zip, self.member = z, member
        self.name = f"{url}::{member}"
        self.file = member.rpartition("/")[2]       # the file name without folders: what id_pattern matches
        self.id = ""


def _show(text: str) -> str:
    """`text` as an error shows it: quoted, and cut when it is long (cells and member names are untrusted)."""
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _more(items: list[str], limit: int = EXAMPLES) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


# ---- the pictures: the members of the zips, their order and their sizes (as jpeg-png-zip-sizes-glob-i565) ----

def _jpeg_size(data: bytes) -> Size | None:
    """(height, width) from the frame header (SOFn) of the JPEG whose first bytes are `data`, or None when the
    frame header lies past them."""
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise ValueError("no marker where one is due")
        marker = data[i + 1]
        if marker == 0xFF:                                      # a fill byte before a marker
            i += 1
        elif marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:  # markers without a segment
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):   # SOFn: length, precision, Y, X
            if i + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return height, width
        elif marker in (0xD9, 0xDA):
            raise ValueError("image data before any frame header")
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _header(p: _Picture) -> Size:
    """(height, width) of picture `p` from its header (a PNG's IHDR, a JPEG's frame header), told to be one or
    the other by its first bytes: the first bytes of the member are inflated, not the member. Which PNGs and
    JPEGs can be decoded is the raw's snippet's to judge; a label needs the size only."""
    with p.zip.open(p.member) as member:
        data = member.read(32)      # a PNG's signature and IHDR
        if data[:8] == PNG:
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError(f"{p.name}: a PNG cut short or without an IHDR chunk")
            width, height = struct.unpack(">II", data[16:24])
            size: Size | None = (height, width)
        elif data[:3] == JPEG:
            data += member.read(HEAD)   # a JPEG's frame header follows its metadata segments
            try:
                size = _jpeg_size(data)
                if size is None:        # metadata (EXIF, a colour profile, a thumbnail) longer than HEAD
                    size = _jpeg_size(data + member.read())
            except ValueError as e:
                raise ValueError(f"{p.name}: not a readable JPEG header ({e})") from None
            if size is None:
                raise ValueError(f"{p.name}: a JPEG without a frame header")
        else:
            raise ValueError(f"{p.name} is neither a PNG nor a JPEG (starts {data[:8]!r}); params.glob must "
                             f"match the pictures only, as the glob of the paired raw ({RAW}) does")
    if not size[0] or not size[1]:
        raise ValueError(f"{p.name}: the header states the size {size[0]}x{size[1]} (height x width)")
    return size


def _open_zip(url: str, io: IO, staged: bool) -> ZipFile:
    """The zip at `url`: staged whole when the binding asks for it, else read by range when it can be (a plain
    URL, a stored member of an outer zip) and staged whole when it cannot (a deflated member of an outer zip, a
    server without Range)."""
    try:
        if staged:
            return ZipFile(io.fetch(url))
        try:
            return ZipFile(io.open(url))
        except NeedsFetch:
            return ZipFile(io.fetch(url))
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the urls are the zips that hold the pictures, as the paired "
                         f"raw ({RAW}) is bound with them, and the tables, urls whose path ends .csv or .tsv") from e


def _folders(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files of each extension, largest first. Folders
    that differ only in their numbers are one line, each number written `#` (`images/#day/mice#/`)."""
    found: dict[str, Counter[str]] = {}
    folders: dict[str, set[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, file = n.rpartition("/")
            line = NUMBER.sub("#", folder) + "/" if folder else "(top level)"
            folders.setdefault(line, set()).add(folder)
            found.setdefault(line, Counter())[
                "." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d].most_common(4))}"
             + (f" in {len(folders[d])} folders)" if len(folders[d]) > 1 else ")") for d in order[:FOLDERS]]
    return "; ".join(lines) + (f"; and {len(order) - FOLDERS} more folders" if len(order) > FOLDERS else "")


def _matched(urls: list[str], glob: object, staged: bool, io: IO) -> list[_Picture]:
    """The pictures the glob matches, in the raw's order (sorted by name as strings within a zip, the zips in
    url order), from the zips' directories alone."""
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'set/images/*', got {glob!r}")
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    found: list[_Picture] = []
    for url in urls:
        z = _open_zip(url, io, staged)
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob or ""))
        if not names:
            what = f"no member of {url} matches {glob!r}" if glob else "params.glob is missing"
            raise ValueError(f"{what}; give params.glob the pattern the paired raw ({RAW}) is bound with, a "
                             "pattern over the member names anchored at the folder of the pictures, such as "
                             f"'<folder>/*'. {url} holds: {_folders(z)}")
        found += [_Picture(z, url, n) for n in names]
    return found


def _offered(pictures: list[_Picture], sizes: list[Size]) -> str:
    """What the pictures offer `size` and `canvas`: each size with its number of files, the most frequent
    first, and the canvas that holds them all with the share of it that would be fill."""
    count = Counter(sizes)
    first: dict[Size, str] = {}
    for p, s in zip(pictures, sizes):
        first.setdefault(s, p.member)
    order = sorted(count, key=lambda s: (-count[s], s))
    listed = "; ".join(f"[{s[0]}, {s[1]}] has {count[s]} (the first is {first[s]})" for s in order[:SIZES])
    if len(order) > SIZES:
        listed += f"; and {len(order) - SIZES} more sizes"
    H, W = max(s[0] for s in sizes), max(s[1] for s in sizes)
    fill = 1 - sum(h * w for h, w in sizes) / (len(sizes) * H * W)
    return (f"the {len(pictures)} files matched have {len(order)} different sizes [height, width]: {listed}. The "
            f"canvas that holds them all is [{H}, {W}], of which {fill:.0%} would be fill")


# ---- the tables: their columns, the row of each picture and its cell ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, separator: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.separator, self.header, self.rows, self.lines = url, separator, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _is_table(url: str) -> bool:
    """Whether the url names a table: its path, or the member it names, ends .csv or .tsv (a query and a
    trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(TABLE_ENDS)


def _separator(text: str) -> str:
    """The table's separator: of comma, semicolon and tab, the one that cuts the header line into the most
    fields."""
    best, most = ",", 1
    for separator in SEPARATORS:
        try:
            fields = len(next(csv.reader(StringIO(text[:1 << 20], newline=""), delimiter=separator), []))
        except csv.Error:
            continue
        if fields > most:
            best, most = separator, fields
    return best


def _read_table(path: Path, url: str) -> _Table:
    """The table at `path` (UTF-8, a BOM accepted; separated by commas, semicolons or tabs): a header line, then
    one row per picture. Names and cells lose the blanks around them. Empty lines are passed over; a row with
    another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a table: a url whose path ends .csv or .tsv is read as a table")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"{url} is not UTF-8 text ({e}), so it is not a table this snippet reads") from e
    separator = _separator(text)
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    reader = csv.reader(StringIO(text, newline=""), delimiter=separator)
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"{url} line {reader.line_num}: {len(cells)} fields, but the header names "
                                 f"{len(header)} columns ({_more([_show(h) for h in header], COLUMNS)}); this "
                                 f"snippet reads a table with a header line, separated by {SEPARATORS[separator]} "
                                 "here")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"{url} line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError(f"{url} has no rows under a header line: not a table with one row per picture")
    return _Table(url, separator, header, rows, lines)


def _offer(tables: list[_Table]) -> str:
    """What the tables offer `column` and `id_column`: the columns that hold 0 and 1 only with the rows of each,
    the columns whose cells all differ with an example, and the others. The columns are those of the first
    table; the counts are over all of them where they share its header."""
    first = tables[0]
    same = [t for t in tables if t.header == first.header]
    rows = sum(len(t.rows) for t in same)
    binary: list[str] = []
    ids: list[str] = []
    others: list[str] = []
    for i, name in enumerate(first.header):
        values = [v for t in same for v in t.column(i)]
        count = Counter(values)
        if set(count) <= {"0", "1"}:
            binary.append(f"{_show(name)} (0 x{count['0']}, 1 x{count['1']})")
        elif len(count) == len(values):
            ids.append(f"{_show(name)} (e.g. {_more([_show(v) for v in values], 3)})")
        else:
            others.append(f"{_show(name)} ({len(count)} values, e.g. {_more([_show(v) for v in sorted(count)], 3)})")
    where = first.url
    if len(tables) > 1:
        where = f"the {len(same)} of the {len(tables)} tables that have the header of {first.url}"
    return (f"{where}: {rows} rows and {len(first.header)} columns, separated by {SEPARATORS[first.separator]}. "
            f"Columns that hold 0 and 1 only, with the rows of each, of which params.column is one: "
            f"{_more(binary, COLUMNS)}. Columns whose cells all differ, of which params.id_column is one: "
            f"{_more(ids, COLUMNS)}. The other columns: {_more(others, COLUMNS)}")


def _column(tables: list[_Table], table: _Table, name: object, param: str, what: str) -> int:
    """The index in `table` of the column `name`, which must be one of its header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column that holds {what} (got {name!r}); "
                         f"{_offer(tables)}")
    at = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(at) != 1:
        problem = "is not a column of" if not at else f"names {len(at)} columns of"
        raise ValueError(f"params.{param}: {name!r} {problem} {table.url}; {_offer(tables)}")
    return at[0]


def _ids(pictures: list[_Picture], pattern: object, cells: list[str]) -> None:
    """Gives each picture its id: the one group of `pattern`, which must match the whole file name. `cells` are
    ids as the table writes them, shown where the pattern does not fit."""
    names = _more([_show(p.file) for p in pictures], 4)
    asked = ("a regular expression that matches the whole file name of a picture (without folders) and whose one "
             "group is the picture's id as params.id_column writes it, e.g. '(\\d+)_cell_.*' for "
             "'45563_cell_6_2_6_2.png' and the cell '45563', or '(.*)\\.png' where the cell is the name without "
             f"its extension. The file names are {names}; the cells of params.id_column are "
             f"{_more([_show(c) for c in cells], 4)}")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"params.id_pattern is needed: {asked} (got {pattern!r})")
    try:
        compiled = re.compile(pattern)
    except re.error as e:
        raise ValueError(f"params.id_pattern {pattern!r} is not a regular expression ({e}); it is {asked}") from e
    if compiled.groups != 1:
        raise ValueError(f"params.id_pattern {pattern!r} has {compiled.groups} groups, not one; it is {asked}")
    unmatched: list[str] = []
    for p in pictures:
        m = compiled.fullmatch(p.file)
        if m is None or m.group(1) is None:
            unmatched.append(_show(p.file))
        else:
            p.id = m.group(1)
    if unmatched:
        raise ValueError(f"params.id_pattern {pattern!r} does not match {len(unmatched)} of the {len(pictures)} "
                         f"file names params.glob matches: {_more(unmatched)}. Every picture has a row, so every "
                         f"file name must give an id; it is {asked}")


def _values(tables: list[_Table], pictures: list[_Picture], params: dict) -> np.ndarray:
    """Each picture's cell of `params.column`, 0 or 1: that of the row whose `params.id_column` holds the
    picture's id. Refused: a cell that is not 0 or 1, two rows of one id, two pictures of one id, a picture
    without a row and a row without a picture."""
    cells: dict[str, tuple[str, str]] = {}      # id -> (its cell of the column, where its row is)
    twice: list[str] = []
    wrong: list[str] = []
    shown: list[str] = []
    rows = 0
    name = ""
    for table in tables:
        id_column = _column(tables, table, params.get("id_column"), "id_column", "each picture's id")
        column = _column(tables, table, params.get("column"), "column", "0 or 1 for each picture")
        if id_column == column:
            raise ValueError(f"params.column and params.id_column both name {table.header[column]!r}: one holds "
                             f"0 or 1 for each picture, the other the picture's id; {_offer(tables)}")
        name = table.header[column]
        rows += len(table.rows)
        for row, line in zip(table.rows, table.lines):
            key, cell = row[id_column], row[column]
            where = f"{table.url} line {line}" if len(tables) > 1 else f"line {line}"
            shown.append(key)
            if cell not in ("0", "1"):
                wrong.append(f"{_show(cell)} ({where}, id {_show(key)})")
            if key in cells:
                twice.append(f"{_show(key)} ({cells[key][1]} and {where})")
            else:
                cells[key] = (cell, where)
    if wrong:
        raise ValueError(f"column {name!r} holds {len(wrong)} cells that are neither 0 nor 1: {_more(wrong)}. "
                         "This snippet reads a column that says for each picture whether it has the class (1) or "
                         f"not (0), and does not guess what another cell means; {_offer(tables)}")
    if twice:
        raise ValueError(f"column {params['id_column']!r} holds {len(twice)} ids in more than one row: "
                         f"{_more(twice)}. A picture has one row, and this snippet does not choose between two")
    _ids(pictures, params.get("id_pattern"), shown)
    by_id: dict[str, _Picture] = {}
    shared: list[str] = []
    for p in pictures:
        if p.id in by_id:
            shared.append(f"{_show(p.id)} ({by_id[p.id].name} and {p.name})")
        by_id.setdefault(p.id, p)
    if shared:
        raise ValueError(f"params.id_pattern {params['id_pattern']!r} gives {len(shared)} ids to more than one "
                         f"picture: {_more(shared)}. A row belongs to one picture: the group must hold what tells "
                         "the pictures apart")
    bare = [f"{_show(p.file)} (id {_show(p.id)})" for p in pictures if p.id not in cells]
    stray = [f"{_show(key)} ({where})" for key, (_, where) in cells.items() if key not in by_id]
    if bare or stray:
        raise ValueError(f"the tables and the zips do not name the same pictures: params.glob matches "
                         f"{len(pictures)} pictures and column {params['id_column']!r} holds {rows} rows; "
                         f"{len(bare)} pictures have no row: {_more(bare)}; {len(stray)} rows have no picture: "
                         f"{_more(stray)}. A row belongs to the picture whose id (the group of params.id_pattern "
                         f"{params['id_pattern']!r} in its file name) equals the row's cell of params.id_column, "
                         "as text. Bind the zips together with their tables, and a glob that matches the pictures "
                         "the tables list")
    return np.array([int(cells[p.id][0]) for p in pictures], dtype=np.uint8)


# ---- the label ----

class _ColumnPlanes:
    """zyx uint8, one plane per picture: the picture's cell of the column (0 or 1) on the pixels the picture
    occupies, 0 on the fill of a canvas."""

    axes = "zyx"                    # z is there for one picture too
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None            # a table states none, and the raw's snippet states none

    def __init__(self, pictures: list[_Picture], values: np.ndarray, plane: Size, padded: bool, column: str) -> None:
        self.column = column                            # the column's name as the table writes it
        self.members = [p.name for p in pictures]       # the picture of each z plane
        self.values = values                            # the column's cell of each z plane's picture, 0 or 1
        self._pictures = pictures
        self._plane = plane
        self._padded = padded       # True: a canvas, pictures centred in 0. False: every picture is the plane
        self._sizes: dict[int, Size] = {}               # the sizes of the canvas pictures read so far
        self.shape: tuple[int, ...] = (len(pictures), *plane)
        # canvas: a read of any box of a plane whose value is 1 costs that picture's header, so the unit is the
        # plane. size: every header was read at open and a read touches no file
        self.access: str = "plane" if padded else "chunk"

    def _rect(self, k: int) -> tuple[int, int, int, int]:
        """(top, left, height, width) of picture k on its plane."""
        H, W = self._plane
        if not self._padded:
            return 0, 0, H, W
        if k not in self._sizes:
            self._sizes[k] = _header(self._pictures[k])
        h, w = self._sizes[k]
        if h > H or w > W:
            raise ValueError(f"{self._pictures[k].name}: the picture is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; nothing is cropped, so give the canvas the paired raw "
                             f"({RAW}) is bound with, one that holds the largest picture of the array")
        return (H - h) // 2, (W - w) // 2, h, w

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(self._plane[0])[y], np.arange(self._plane[1])[x]
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)     # IndexError as numpy raises it
        out = np.zeros((len(k), len(rows), len(cols)), self.dtype)
        for i, plane in enumerate(k.tolist()):
            if self.values[plane]:      # a plane whose value is 0 is 0 throughout, wherever its picture lies
                top, left, h, w = self._rect(plane)
                on_y = (rows >= top) & (rows < top + h)
                on_x = (cols >= left) & (cols < left + w)
                out[i] = on_y[:, None] & on_x[None, :]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]


def _pair(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    size, canvas, staged = p.get("size"), p.get("canvas"), p.get("staged", False)
    for key, value in (("size", size), ("canvas", canvas)):
        if value is not None and not _pair(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if size is not None and canvas is not None:
        raise ValueError(f"params.size {size} and params.canvas {canvas} are both given: an array is the pictures "
                         "of one size as they are (size), or every picture on a canvas (canvas), not both; give "
                         f"the one the paired raw ({RAW}) is bound with")
    if not isinstance(staged, bool):
        raise ValueError(f"params.staged must be true or false, got {staged!r}")
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if not tables or not zips:
        raise ValueError(f"{NAME} takes the zips that hold the pictures, as the paired raw ({RAW}) is bound with "
                         "them, and the tables that hold a row for each of their pictures, urls whose path ends "
                         f".csv or .tsv (a plain url, or a zip member as <zip url>::<member>); got {list(src.urls)}")
    if len(set(tables)) != len(tables):
        raise ValueError("the urls name the same table twice")

    pictures = _matched(zips, p.get("glob"), staged, io)
    values = _values([_read_table(io.fetch(url), url) for url in tables], pictures, p)
    column = p["column"].strip()
    if canvas is not None:
        return _ColumnPlanes(pictures, values, (canvas[0], canvas[1]), True, column)
    sizes = [_header(q) for q in pictures]
    if size is None and len(set(sizes)) == 1:       # one size: the array is every picture as it is
        return _ColumnPlanes(pictures, values, sizes[0], False, column)
    if size is None:
        raise ValueError(f"the pictures differ in size and an array has one shape: {_offered(pictures, sizes)}. "
                         f"Give params.size or params.canvas as the paired raw ({RAW}) is bound with it")
    kept = [k for k, s in enumerate(sizes) if s == (size[0], size[1])]
    if not kept:
        raise ValueError(f"no matched picture has params.size {size}: {_offered(pictures, sizes)}")
    return _ColumnPlanes([pictures[k] for k in kept], values[kept], (size[0], size[1]), False, column)
