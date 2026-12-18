"""The class of each picture, from a column of a CSV table or from the name of the picture's folder, as a label on
the canvas planes of png-zip-canvas-glob-krokicki-73: plane k holds the class id of picture k on the pixels
picture k occupies, and 0 around them.

Such a dataset is a zip of PNG crops, one per object and not all of one size, whose only annotation is one class
per picture: a table with a row per picture (a column with the picture's file name, a column with its class), or
the folder the picture lies in (Zenodo 14191724: `Live_vs_Dead.zip` with 8,250 `Live_vs_Dead/Data/Day<N>/*.png`
and `Live_vs_Dead/Final_Features_PI_dead_vs_live.csv`, whose column `Names` holds a phase crop's file name and
`Cell_type` 'Dead' or 'live'). The pictures are read by png-zip-canvas-glob-krokicki-73, one per z plane, each
unchanged in the centre of a canvas (height, width) with fill around it. This snippet presents the class on those
planes, zyx uint8: the same members (`params.glob`, sorted by name as strings within a zip, the zips in url
order), kept by the same size params (`canvas`, `skip_larger`, `skip_fitting`, `count`), and the rectangle picture
k occupies, rows (H - h) // 2 to + h and columns (W - w) // 2 to + w, filled with the id `params.classes` gives the
picture's class. The fill around a picture is 0: it is no picture, so it has no class.

With a table among the urls (a url whose path ends .csv or .tsv), a picture's class is the cell of
`params.class_column` in the row whose `params.image_column` names the picture. A picture that no row names has
no class: its plane is 0 throughout, and the binding states how many there are (`images_without_row`), as it
states how many rows name no picture (`rows_without_image`); the error of a wrong number names them. Without a
table, a picture's class is the name of the folder that holds it.

Open reads each zip's directory, the table whole, and the PNG header (IHDR) of every picture the glob matches, as
the raw's snippet does and over the same byte ranges. No pixel is decoded, and a read touches no file.
"""
import csv
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-folder-class-png-zip-canvas-glob-i1095"
RAW = "png-zip-canvas-glob-krokicki-73"     # the snippet that reads the pictures on the same planes
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 29                   # a PNG's signature (8) and its IHDR chunk up to the interlace byte
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
SLACK = 1024                # allowed for a local header's extra field, whose length the directory does not give
GAP = 1 << 20               # headers closer together than io's 1 MiB blocks are read in one request ...
RUN = 64 << 20              # ... of at most this many bytes
TABLE_ENDS = (".csv", ".tsv")
SEPARATORS = {",": "','", ";": "';'", "\t": "a tab"}
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
MAX_ID = 255                # ids are uint8, and 0 is the fill and a picture without a class
FEW = 20                    # a column with at most this many distinct values is listed with all of them
LISTED = 40                 # folders, columns or values listed in an error
EXAMPLES = 8                # pictures or rows named in an error
CUT = 60                    # characters of a cell or name shown in an error


# ---- the pictures: the members of the zips, their order and their sizes (as png-zip-canvas-glob-krokicki-73) ----

class _Picture:
    """One member that the glob matches: the name errors call it by, its folder, and its height and width."""

    def __init__(self, url: str, info: ZipInfo) -> None:
        self.info, self.member = info, info.filename
        self.name = f"{url}::{info.filename}"
        self.folder = info.filename.rpartition("/")[0].rpartition("/")[2]   # the folder that holds it directly
        self.height, self.width = 0, 0      # from its PNG header, once read


def _show(text: str) -> str:
    """`text` as an error shows it: quoted, and cut when it is long (a table's cells are untrusted and may be)."""
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _more(items: list[str], limit: int) -> str:
    """`items` joined, cut at `limit` with the number left out."""
    rest = f" and {len(items) - limit} more" if len(items) > limit else ""
    return f"{', '.join(items[:limit]) or 'none'}{rest}"


def _counts(values: list[str], limit: int = LISTED) -> str:
    """The distinct values with how often each occurs, as an error names them."""
    counts = Counter(values)
    return _more([f"{_show(v)} (x{counts[v]})" for v in sorted(counts)], limit)


def _holds(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each, by extension."""
    counts: dict[str, Counter[str]] = {}
    for n in z.namelist():
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            counts.setdefault(folder + "/" if folder else "(top level)", Counter())[ext] += 1
    lines = [f"{_show(folder)}: " + ", ".join(f"{n} {ext}" for ext, n in sorted(by_ext.items()))
             for folder, by_ext in sorted(counts.items())]
    return f"it holds {_more(lines, LISTED)}"


def _open_zip(url: str, io: IO) -> tuple[ZipFile, BinaryIO]:
    """The zip at `url` and the file it is read through: by range when it can be (a plain URL, a stored member of
    an outer zip), else staged whole (a deflated member of an outer zip, a server without Range)."""
    try:
        try:
            f = io.open(url)
        except NeedsFetch:
            f = open(io.fetch(url), "rb")
        return ZipFile(f), f
    except BadZipFile as e:
        raise ValueError(f"{url} is not a zip ({e}); the urls are the zip that holds the pictures, as the paired "
                         f"raw ({RAW}) is bound with it, and for a class table one url whose path ends .csv or "
                         ".tsv") from e


def _head(at: Callable[[int, int], bytes], info: ZipInfo, name: str) -> bytes:
    """The first HEAD bytes of a member's data, inflated if need be; `at(pos, n)` gives n bytes of the zip."""
    local = at(info.header_offset, 30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise ValueError(f"{name}: the zip has no local file header where its directory says")
    if info.flag_bits & 1:
        raise ValueError(f"{name} is encrypted")
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    data = info.header_offset + 30 + name_len + extra_len
    if info.compress_type == ZIP_STORED:
        return at(data, min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        try:
            return zlib.decompressobj(-15).decompress(at(data, min(INFLATE, info.compress_size)), HEAD)
        except zlib.error as e:
            raise ValueError(f"{name}: the member's deflate stream does not inflate ({e})") from e
    raise ValueError(f"{name}: zip compression method {info.compress_type}; stored and deflated members are read")


def _heads(f: BinaryIO, infos: list[ZipInfo], url: str) -> list[bytes]:
    """The first HEAD bytes of each member's data. Members that lie close together in the zip are read in one piece
    (io reads in 1 MiB blocks whatever is asked, and a request for a long run is cheaper than one per member): the
    runs the raw's snippet reads for the same members, so the two share what io has cached."""
    span = {id(i): 30 + 2 * len(i.filename.encode()) + SLACK + (HEAD if i.compress_type == ZIP_STORED else INFLATE)
            for i in infos}
    heads: dict[int, bytes] = {}
    order = sorted(infos, key=lambda i: i.header_offset)
    k = 0
    while k < len(order):
        start = order[k].header_offset
        end, j = start + span[id(order[k])], k + 1
        while j < len(order) and order[j].header_offset - end < GAP and order[j].header_offset - start < RUN:
            end, j = max(end, order[j].header_offset + span[id(order[j])]), j + 1
        f.seek(start)
        run = f.read(end - start)       # short at the end of the zip

        def at(pos: int, n: int, start: int = start, run: bytes = run) -> bytes:
            if start <= pos and pos + n <= start + len(run):
                return run[pos - start:pos - start + n]
            f.seek(pos)                 # an extra field longer than SLACK: read where the header points
            return f.read(n)

        for info in order[k:j]:
            heads[id(info)] = _head(at, info, f"{url}::{info.filename}")
        k = j
    return [heads[id(i)] for i in infos]


def _png_size(head: bytes, name: str) -> tuple[int, int]:
    """(height, width) from the start of a PNG. Its bit depth and colour type are the raw's snippet's to judge."""
    if head[:8] != PNG:
        raise ValueError(f"{name} is not a PNG (starts {head[:8]!r}); params.glob must match the pictures only, as "
                         "the paired raw's glob does")
    if len(head) < HEAD or head[12:16] != b"IHDR":
        raise ValueError(f"{name}: a PNG without an IHDR chunk after its signature")
    width, height = struct.unpack(">II", head[16:24])
    if not height or not width:
        raise ValueError(f"{name}: the PNG header states the size {height}x{width} (height x width)")
    return height, width


def _matched(urls: list[str], glob: object, io: IO) -> tuple[list[_Picture], list[tuple[str, BinaryIO, int, int]]]:
    """The pictures the glob matches, in the raw's order (sorted by name as strings within a zip, the zips in url
    order), from the zips' directories alone; and per zip (url, the file it is read through, where its pictures
    start and end in the list)."""
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::'); the pattern "
                             "for the pictures inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    found: list[_Picture] = []
    zips: list[tuple[str, BinaryIO, int, int]] = []
    for url in urls:
        z, f = _open_zip(url, io)
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed: the member name pattern of the pictures, the glob the paired "
                             f"raw ({RAW}) is bound with, e.g. 'train/images/img_*.png' (got {glob!r}); {url}: "
                             f"{_holds(z)}")
        names = sorted(n for n in z.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_holds(z)}")
        zips.append((url, f, len(found), len(found) + len(names)))
        found += [_Picture(url, z.getinfo(n)) for n in names]
    return found, zips


def _sizes(found: list[_Picture]) -> str:
    """What the pictures offer a canvas: the range of their heights and widths."""
    hs, ws = [p.height for p in found], [p.width for p in found]
    return (f"the {len(found)} pictures the glob matches are {min(hs)} to {max(hs)} pixels high and {min(ws)} to "
            f"{max(ws)} wide, so the smallest canvas that holds them all is [{max(hs)}, {max(ws)}]")


# ---- the table: its columns, the row of each picture and the class of each row ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, separator: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.separator, self.header, self.rows, self.lines = url, separator, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _is_table(url: str) -> bool:
    """Whether the url names the class table: its path, or the member it names, ends .csv or .tsv (a query and a
    trailing /content left out)."""
    path = url.partition("?")[0].partition("#")[0].lower()
    return path.removesuffix("/content").endswith(TABLE_ENDS)


def _separator(text: str) -> str:
    """The table's separator: of comma, semicolon and tab, the one that cuts the header line into the most fields."""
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
    """The table at `path` (UTF-8, a BOM accepted; separated by commas, semicolons or tabs, quoted cells may hold
    line breaks): a header line, then one row per picture. Names and cells lose the blanks around them. Empty
    lines are passed over; a row with another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"{url} is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a class table this "
                         "snippet reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError(f"{url} is a zip, not a table: the urls are the zip that holds the pictures and, for a "
                         "class table, one url whose path ends .csv or .tsv")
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
                                 f"{len(header)} columns ({_more([_show(h) for h in header], LISTED)}); this "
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


def _tails(member: str) -> list[str]:
    """What a cell may name a member by: its whole name, or its end after any '/' (the file name is the last)."""
    parts = member.split("/")
    return ["/".join(parts[i:]) for i in range(len(parts))]


def _offer(table: _Table, named: dict[str, list[int]]) -> str:
    """What the table offers the column params: the columns whose cells name pictures, the columns of few values
    with those values, and the names of the others."""
    names: list[str] = []
    few: list[str] = []
    others: list[str] = []
    for i, name in enumerate(table.header):
        values = table.column(i)
        hits = sum(v in named for v in values)
        if hits:
            names.append(f"{_show(name)} ({hits} of {len(values)} rows name one, e.g. {_show(values[0])})")
        elif len(set(values)) <= FEW:
            few.append(f"{_show(name)} ({len(set(values))}: {_counts(values, FEW)})")
        else:
            others.append(_show(name))
    return (f"the table has {len(table.rows)} rows and {len(table.header)} columns, separated by "
            f"{SEPARATORS[table.separator]}. Columns whose cells name pictures that params.glob matches (a member's "
            f"name, or its end after a '/'), of which params.image_column is one: {_more(names, LISTED)}. Columns of "
            f"at most {FEW} distinct values, each with its rows, of which params.class_column is one: "
            f"{_more(few, LISTED)}. The other columns: {_more(others, LISTED)}")


def _column(table: _Table, name: object, param: str, what: str, named: dict[str, list[int]]) -> int:
    """The index of the column `name`, which must be one of the header's, once."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"params.{param} is needed, the name of the column of {table.url} that holds {what} (got "
                         f"{name!r}); {_offer(table, named)}")
    at = [i for i, h in enumerate(table.header) if h == name.strip()]
    if len(at) != 1:
        problem = "is not a column of" if not at else f"names {len(at)} columns of"
        raise ValueError(f"params.{param}: {name!r} {problem} {table.url}; {_offer(table, named)}")
    return at[0]


def _whole(value: object, least: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _table_classes(table: _Table, found: list[_Picture], params: dict) -> list[str | None]:
    """Each picture's class as the table gives it, None for a picture that no row names: the class column's cell
    in the row whose image column names the picture. Refused: a cell that names several pictures, rows that give
    one picture different classes, and numbers of pictures without a row and of rows without a picture other than
    those the binding states."""
    named: dict[str, list[int]] = {}        # what a cell may hold -> the pictures it names
    for k, p in enumerate(found):
        for tail in _tails(p.member):
            named.setdefault(tail, []).append(k)
    image_column = _column(table, params.get("image_column"), "image_column", "each picture's file name", named)
    class_column = _column(table, params.get("class_column"), "class_column", "each picture's class", named)
    image_name, class_name = _show(table.header[image_column]), _show(table.header[class_column])
    pins: dict[str, int] = {}
    for key in ("images_without_row", "rows_without_image"):
        pins[key] = params.get(key, 0)
        if not _whole(pins[key], 0):
            raise ValueError(f"params.{key} must be a whole number, 0 or more, got {pins[key]!r}")

    classes: list[str | None] = [None] * len(found)
    first: dict[int, int] = {}              # picture -> the first row that names it
    several: list[str] = []          # cells that name more than one picture
    differ: list[str] = []           # pictures that two rows give different classes
    stray: list[str] = []            # rows that name no picture
    for r, row in enumerate(table.rows):
        cell, line = row[image_column], table.lines[r]
        pictures = named.get(cell, [])
        if len({found[k].name for k in pictures}) > 1:
            several.append(f"{_show(cell)} (line {line}) names {len(pictures)}, e.g. {found[pictures[0]].name} and "
                           f"{found[pictures[1]].name}")
        elif not pictures:
            stray.append(f"{_show(cell)} (line {line})")
        for k in pictures:
            if k in first and classes[k] != row[class_column]:
                differ.append(f"{found[k].name}: {_show(str(classes[k]))} on line {table.lines[first[k]]} and "
                              f"{_show(row[class_column])} on line {line}")
            elif k not in first:
                first[k], classes[k] = r, row[class_column]
    if several:
        raise ValueError(f"{len(several)} cells of column {image_name} of {table.url} name more than one picture "
                         f"that params.glob matches: {_more(several, EXAMPLES)}. A cell names the member it equals "
                         "or that ends with it after a '/', so file names that several folders share need a column "
                         f"with enough of the path, or a glob for one folder; {_offer(table, named)}")
    if differ:
        raise ValueError(f"column {class_name} of {table.url} gives {len(differ)} pictures two classes: "
                         f"{_more(differ, EXAMPLES)}. A picture has one class, and this snippet does not choose "
                         "between two rows")
    bare = [repr(p.member) for k, p in enumerate(found) if k not in first]
    if len(bare) != pins["images_without_row"] or len(stray) != pins["rows_without_image"]:
        raise ValueError(
            f"{table.url} and the zip do not name the same pictures as the binding states it: of the {len(found)} "
            f"pictures params.glob matches, {len(bare)} are named by no row of column {image_name} (params."
            f"images_without_row is {pins['images_without_row']}): {_more(bare, EXAMPLES)}; of the "
            f"{len(table.rows)} rows, {len(stray)} name no such picture (params.rows_without_image is "
            f"{pins['rows_without_image']}): {_more(stray, EXAMPLES)}. A picture without a row has no class and its "
            "plane is 0 throughout; a row without a picture is not read. Where the columns are the right ones, "
            f"state these numbers in the binding, with the reason; {_offer(table, named)}")
    return classes


# ---- the label ----

def _ids(classes: object, values: list[str | None], what: str) -> np.ndarray:
    """Each picture's class id, 0 for a picture without a class: what `classes` (class -> id) gives its value.
    Refused: a mapping that is none of names to ids from 1 to MAX_ID, and one that leaves out a value."""
    held = [v for v in values if v is not None]
    holds = f"{what} are, each with its pictures: {_counts(held)}"
    asked = (f"params.classes is needed: a mapping of each of these to its class id, a whole number from 1 to "
             f"{MAX_ID} (0 is the fill around a picture and a picture without a class), e.g. "
             "{Dead: 1, live: 2}; quote a name that YAML would read as a number or as true or false")
    if not isinstance(classes, dict) or not classes:
        raise ValueError(f"{asked} (got {classes!r}); {holds}")
    ids: dict[str, int] = {}
    for name, number in classes.items():
        if not isinstance(name, (str, int)) or isinstance(name, bool) or not _whole(number) or number > MAX_ID:
            raise ValueError(f"params.classes: {name!r}: {number!r} is not a name with an id from 1 to {MAX_ID}; "
                             f"{asked}; {holds}")
        if str(name).strip() in ids:
            raise ValueError(f"params.classes names {str(name).strip()!r} twice (as text and as a number)")
        ids[str(name).strip()] = number
    counts = Counter(held)
    unnamed = [f"{_show(v)} (x{counts[v]})" for v in sorted(counts) if v not in ids]
    if unnamed:
        raise ValueError(f"params.classes {ids} leaves out {len(unnamed)} of the classes: {_more(unnamed, LISTED)}. "
                         f"A picture whose class has no id would be 0, which says it has no class; {holds}. Name "
                         "every one of these (a name no picture has is allowed and keeps its id)")
    return np.array([0 if v is None else ids[v] for v in values], dtype=np.uint8)


class _ClassCanvas:
    """zyx uint8, one plane per picture: the class id of picture k on the pixels picture k occupies in the centre
    of its plane, 0 on the rest (and on the whole plane of a picture without a class)."""

    def __init__(self, pictures: list[_Picture], ids: np.ndarray, classes: dict[str, int],
                 canvas: tuple[int, int]) -> None:
        self.classes = classes                          # class name -> id, as the binding gives it
        self.members = [p.name for p in pictures]       # the picture of each z plane
        self.ids = ids                                  # the class id of each z plane's picture, 0 for none
        self._canvas = canvas
        self._h = np.array([p.height for p in pictures])
        self._w = np.array([p.width for p in pictures])
        self._top = (canvas[0] - self._h) // 2          # where the raw's snippet puts the picture: in the centre
        self._left = (canvas[1] - self._w) // 2
        self.axes: str = "zyx"                          # z is there for one picture too
        self.shape: tuple[int, ...] = (len(pictures), *canvas)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None      # a class has none, and the raw's snippet states none
        self.access: str = "chunk"                      # every size was read at open: a read touches no file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(self._canvas[0])[y], np.arange(self._canvas[1])[x]
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)     # IndexError as numpy raises it
        top, left = self._top[k][:, None], self._left[k][:, None]
        on_y = (rows[None, :] >= top) & (rows[None, :] < top + self._h[k][:, None])     # (planes, rows)
        on_x = (cols[None, :] >= left) & (cols[None, :] < left + self._w[k][:, None])   # (planes, columns)
        out = (on_y[:, :, None] & on_x[:, None, :]) * self.ids[k][:, None, None]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]


def _size(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) for v in value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, count, skip_larger, skip_fitting = p.get("canvas"), p.get("count"), p.get("skip_larger", False), \
        p.get("skip_fitting")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) > 1 or not zips:
        raise ValueError(f"{NAME} takes the zip that holds the pictures (as the paired raw is bound with it) and at "
                         "most one class table, a url whose path ends .csv or .tsv (a plain url or a zip member); "
                         f"got {list(src.urls)}")
    for_table = [key for key in ("image_column", "class_column", "images_without_row", "rows_without_image")
                 if key in p]
    if not tables and for_table:
        raise ValueError(f"params.{', params.'.join(for_table)}: only for a class table, and none of the urls is "
                         f"one (a url whose path ends .csv or .tsv, e.g. <zip url>::<folder>/classes.csv): got "
                         f"{list(src.urls)}. Without a table, a picture's class is the name of its folder")

    found, zip_files = _matched(zips, p.get("glob"), io)
    if tables:
        values = _table_classes(_read_table(io.fetch(tables[0]), tables[0]), found, p)
        what = f"the classes that column {p['class_column'].strip()!r} of {tables[0]} gives the pictures"
    else:
        nowhere = [q.name for q in found if not q.folder]
        if nowhere:
            raise ValueError(f"{len(nowhere)} of the pictures params.glob matches lie in no folder, e.g. "
                             f"{nowhere[0]}; without a class table (a url whose path ends .csv or .tsv) a "
                             "picture's class is the name of the folder that holds it")
        values = [q.folder for q in found]
        what = ("the classes, which without a class table among the urls are the names of the folders that hold "
                "the pictures,")
    ids = _ids(p.get("classes"), values, what)

    for url, f, start, end in zip_files:
        heads = _heads(f, [q.info for q in found[start:end]], url)
        for q, head in zip(found[start:end], heads):
            q.height, q.width = _png_size(head, q.name)
    if canvas is None:
        raise ValueError(f"params.canvas is needed: [height, width] of every plane, the canvas the paired raw "
                         f"({RAW}) is bound with; {_sizes(found)}")
    H, W = canvas
    larger = [q for q in found if q.height > H or q.width > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the pictures are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0].name} ({larger[0].height}x{larger[0].width}); {_sizes(found)}. Nothing is "
                         "cropped: give the canvas the paired raw is bound with, and skip_larger: true if the raw "
                         "has it")
    kept = [k for k, q in enumerate(found) if q.height <= H and q.width <= W
            and not (skip_fitting and q.height <= skip_fitting[0] and q.width <= skip_fitting[1])]
    if not kept:
        raise ValueError(f"no picture is left: {len(larger)} are larger than params.canvas {H}x{W} and the others "
                         f"fit params.skip_fitting {skip_fitting}; {_sizes(found)}")
    if count is not None and count != len(kept):
        raise ValueError(f"params.count is {count}, but the urls, params.glob and the size params choose "
                         f"{len(kept)} pictures (of {len(found)} the glob matches)")
    names = {str(name).strip(): number for name, number in p["classes"].items()}
    return _ClassCanvas([found[k] for k in kept], ids[kept], names, (H, W))
