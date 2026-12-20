"""PNG pictures of differing height and width that a glob picks from the members of a zip taken whole, one picture
per z plane on a canvas, and the class a CSV table gives each picture as a label on the same planes.

Such a dataset is a zip of object crops (in situ plankton ROIs: Zenodo 21737141, `NorthSea_CPICS_ROIs.zip` with
15,659 RGB PNGs and `NorthSea_ISIIS_ROIs_without_background.zip` with 46,331 grey PNGs, 16 to 4608 pixels high)
and one table beside it with a row per picture (`ROI_annotations_and_metadata.csv`: `image_name` the member's
file name, `CustomName` its class, `pixel_size_mu` its pixel size, which is not the same for every picture).

One snippet reads both sides, so the planes of a label are the planes of its raw:

- the pictures: the members of each zip (the urls that are no table, in url order) that `params.glob` matches,
  sorted by name as strings; with `params.where`, of those the ones whose table row has the values it names;
  of those the ones the size params keep (`canvas`, `skip_larger`, `skip_fitting`). `params.count` pins how many.
- a raw (no `class_column`): picture k unchanged in the centre of plane k, at row (H - h) // 2 and column
  (W - w) // 2 of the canvas [H, W], `params.fill` around it. Grey PNGs are `zyx`, RGB PNGs `zcyx` with R, G, B
  along c; 8 bit samples are uint8, 16 bit uint16. An array holds one kind.
- a label (`class_column`): `zyx`, the id `params.classes` gives the picture's class on the rectangle the picture
  occupies, 0 on the fill around it and on the whole plane of a picture that no row names.

Every zip is staged whole with `io.fetch` at open (once per job, whatever the number of arrays that name it):
the pictures are far smaller than the 1 MiB blocks `io` reads by range, so their headers cost nearly the whole
zip either way, as tens of thousands of requests instead of one file. Open then reads the zip's directory, the
PNG header (IHDR) of every picture the glob matches and, where a table is among the urls, the table. A read of a
raw decodes the pictures of the planes it meets and no others; a read of a label touches no file.
"""
import csv
import json
import struct
import zlib
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import BinaryIO, TypeVar
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "png-zip-whole-canvas-csv-class-i1546"
PNG = b"\x89PNG\r\n\x1a\n"
HEAD = 26                   # a PNG's signature (8) and its IHDR chunk up to the colour type
INFLATE = 4096              # compressed bytes of a deflated member read to inflate its first HEAD bytes
COLOURS = {0: "grey", 2: "RGB", 3: "palette", 4: "grey with alpha", 6: "RGB with alpha"}
READ = {(0, 8): ("zyx", "uint8"), (0, 16): ("zyx", "uint16"),       # (colour type, bit depth) -> axes, dtype
        (2, 8): ("zcyx", "uint8"), (2, 16): ("zcyx", "uint16")}
TABLE_ENDS = (".csv", ".tsv")
SEPARATORS = {",": "','", ";": "';'", "\t": "a tab"}
MAX_TABLE = 1 << 28         # bytes of a table this snippet reads whole
MAX_ID = 65535              # ids are uint8 where the largest is at most 255, else uint16; 0 is never a class
MAX_CLASSES = 2000          # distinct values of a column listed as classes; more are no classes
FEW = 20                    # a column with at most this many distinct values is listed with all of them
LISTED = 40                 # folders, columns or values listed in an error that does not list them all
EXAMPLES = 8                # pictures or rows named in an error
CUT = 80                    # characters of a cell or name shown in an error

T = TypeVar("T")
Size = tuple[int, int]

# What open learns of a staged file, kept for the other arrays of the job that name the same file (a binding of
# size classes opens one zip of 46,331 members and one table of 61,990 rows some forty times): keyed by what made
# it and the file's path, length and time of writing. It holds nothing an array changes.
_KEPT: dict[tuple[str, str, int, int], object] = {}


def _once(path: Path, make: Callable[[Path], T]) -> T:
    stat = path.stat()
    key = (make.__name__, str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _KEPT:
        _KEPT[key] = make(path)
    return _KEPT[key]       # type: ignore[return-value]


def _show(text: object) -> str:
    """`text` as an error shows it: quoted, and cut when it is long (names and cells are untrusted)."""
    text = str(text)
    return repr(text if len(text) <= CUT else text[:CUT] + "...")


def _more(items: list[str], limit: int | None = None) -> str:
    """`items` joined; cut at `limit`, when there is one, with the number left out."""
    if limit is None or len(items) <= limit:
        return ", ".join(items) or "none"
    return f"{', '.join(items[:limit])} and {len(items) - limit} more"


def _counts(values: list[str], limit: int | None = None) -> str:
    """The distinct values, sorted, with how often each occurs."""
    counts = Counter(values)
    return _more([f"{_show(v)} (x{counts[v]})" for v in sorted(counts)], limit)


def _whole(value: object, least: int = 1) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _size(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_whole(v) for v in value)


# ---- the pictures: the members of the staged zips, their order, kinds and sizes ----

class _Zip:
    """A staged zip: its directory, and the PNG header of each member once it was asked for."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file = ZipFile(path)       # kept open: a read takes its picture through it (ZipFile locks its reads)
        self.heads: dict[str, tuple[int, int, int, int] | str] = {}     # member -> (h, w, colour, depth) or a fault

    def measure(self, infos: list[ZipInfo]) -> None:
        """Read the PNG header of each of `infos` that was not read yet, in the order they lie in the zip."""
        todo = sorted((i for i in infos if i.filename not in self.heads), key=lambda i: i.header_offset)
        if todo:
            with open(self.path, "rb") as f:
                for info in todo:
                    self.heads[info.filename] = _png_header(_start(f, info))


def _zip(path: Path) -> _Zip:
    return _Zip(path)


def _start(f: BinaryIO, info: ZipInfo) -> bytes | str:
    """The first HEAD bytes of a member's data, inflated if need be; or what keeps them from being read."""
    f.seek(info.header_offset)
    local = f.read(30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        return "the zip has no local file header where its directory says"
    if info.flag_bits & 1:
        return "an encrypted member"
    name_len, extra_len = struct.unpack("<2H", local[26:30])
    f.seek(info.header_offset + 30 + name_len + extra_len)
    if info.compress_type == ZIP_STORED:
        return f.read(min(HEAD, info.compress_size))
    if info.compress_type == ZIP_DEFLATED:
        try:
            return zlib.decompressobj(-15).decompress(f.read(min(INFLATE, info.compress_size)), HEAD)
        except zlib.error as e:
            return f"a deflate stream that does not inflate ({e})"
    return f"zip compression method {info.compress_type} (stored and deflated members are read)"


def _png_header(head: bytes | str) -> tuple[int, int, int, int] | str:
    """(height, width, colour type, bit depth) from the start of a PNG, or what is wrong with it."""
    if isinstance(head, str):
        return head
    if head[:8] != PNG:
        return f"not a PNG (starts {head[:8]!r})"
    if len(head) < HEAD or head[12:16] != b"IHDR":
        return "a PNG without an IHDR chunk after its signature"
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if not height or not width:
        return f"a PNG whose header states the size {height}x{width} (height x width)"
    return height, width, colour, depth


class _Picture:
    """One member that the glob matches: the zip it is read from, the name errors call it by, and what its PNG
    header states."""
    __slots__ = ("zip", "info", "member", "name", "h", "w", "kind")

    def __init__(self, url: str, z: _Zip, info: ZipInfo) -> None:
        self.zip, self.info, self.member = z, info, info.filename
        self.name = f"{url}::{info.filename}"
        self.h, self.w, self.kind = 0, 0, (0, 0)

    def pixels(self) -> np.ndarray:
        """The picture decoded: (h, w) grey or (h, w, 3) RGB, in the type its header states."""
        try:
            data = self.zip.file.read(self.info)        # checks the member's CRC
            pixels = imagecodecs.png_decode(data)
        except Exception as e:
            raise ValueError(f"{self.name} could not be decoded as a PNG ({type(e).__name__}: {e})") from e
        axes, dtype = READ[self.kind]
        want = (self.h, self.w) if axes == "zyx" else (self.h, self.w, 3)
        if pixels.shape != want or pixels.dtype != np.dtype(dtype):
            raise ValueError(f"{self.name} decodes to {pixels.dtype} {pixels.shape}, not to the {dtype} {want} its "
                             f"header states ({_kind(self.kind)}); a PNG whose transparency chunk adds a sample is "
                             "not read by this snippet")
        return pixels


def _kind(kind: tuple[int, int]) -> str:
    return f"{COLOURS.get(kind[0], f'colour type {kind[0]}')} {kind[1]} bit"


def _holds(z: ZipFile) -> str:
    """What a zip offers a glob: its folders with the number of files directly in each by extension, and a first
    file."""
    counts: dict[str, Counter[str]] = {}
    first: dict[str, str] = {}
    for n in sorted(z.namelist()):
        if not n.endswith("/"):
            folder, _, base = n.rpartition("/")
            folder = folder + "/" if folder else "(top level)"
            ext = "." + base.rpartition(".")[2] if "." in base else "(no extension)"
            counts.setdefault(folder, Counter())[ext] += 1
            first.setdefault(folder, n)
    lines = [f"{_show(folder)}: {', '.join(f'{n} {ext}' for ext, n in sorted(by_ext.items()))} (e.g. "
             f"{_show(first[folder])})" for folder, by_ext in sorted(counts.items())]
    return f"it holds {_more(lines, LISTED)}"


def _matched(urls: list[str], glob: object, io: IO) -> list[_Picture]:
    """The pictures the glob matches, sorted by name as strings within a zip, the zips in url order, each zip
    staged whole and each picture's PNG header read."""
    for url in urls:
        if url.count("::", max(url.find("/", url.find("://") + 3), 0)) > 1:
            raise ValueError(f"{url}: a url names the zip that holds the pictures (at most one '::', for a zip "
                             "inside a zip); the pattern for the pictures inside it goes in params.glob")
    urls = [u for url in urls for u in io.expand(url)]      # an outer `<zip>::<glob>` over several inner zips
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same zip twice")
    found: list[_Picture] = []
    for url in urls:
        try:
            z = _once(io.fetch(url), _zip)
        except BadZipFile as e:
            raise ValueError(f"{url} is not a zip ({e}); the urls are the zips that hold the pictures and at most "
                             "one table, a url whose path ends .csv or .tsv") from e
        if not isinstance(glob, str) or not glob:
            raise ValueError(f"params.glob is needed: an fnmatch pattern over the member names of each zip (`*` "
                             f"also crosses '/'), e.g. 'NorthSea_CPICS_ROIs/CPICS_*.png' (got {glob!r}); {url}: "
                             f"{_holds(z.file)}")
        names = sorted(n for n in z.file.namelist() if not n.endswith("/") and fnmatchcase(n, glob))
        if not names:
            raise ValueError(f"no member of {url} matches params.glob {glob!r}; {_holds(z.file)}")
        infos = [z.file.getinfo(n) for n in names]
        z.measure(infos)
        faults = [f"{url}::{n}: {z.heads[n]}" for n in names if isinstance(z.heads[n], str)]
        if faults:
            raise ValueError(f"{len(faults)} of the {len(names)} members of {url} that params.glob {glob!r} "
                             f"matches are not pictures this snippet reads: {_more(faults, EXAMPLES)}. The glob "
                             f"must match the pictures only; {_holds(z.file)}")
        for info in infos:
            picture = _Picture(url, z, info)
            picture.h, picture.w, *kind = z.heads[info.filename]
            picture.kind = (kind[0], kind[1])
            found.append(picture)
    return found


def _step(n: int) -> int:
    """The smallest of 64, 128, 256, ... that is at least n."""
    s = 64
    while s < n:
        s *= 2
    return s


def _fill_share(pictures: list[_Picture], canvas: Size) -> str:
    """The share of an array's pixels that would be fill, were `pictures` its planes on `canvas`."""
    return f"{1 - sum(p.h * p.w for p in pictures) / (len(pictures) * canvas[0] * canvas[1]):.0%}"


def _kinds(pictures: list[_Picture]) -> str:
    """The kinds of PNG among `pictures`, each with its number and a first file."""
    first: dict[tuple[int, int], _Picture] = {}
    for p in pictures:
        first.setdefault(p.kind, p)
    counts = Counter(p.kind for p in pictures)
    return ", ".join(f"{counts[k]} {_kind(k)} (e.g. {first[k].name})" for k in sorted(counts))


def _sizes(pictures: list[_Picture]) -> str:
    """What the pictures offer a canvas: their kinds, the range of their heights and widths, how many are of each
    size class of a chain of squares with the class's share of fill, and the smallest canvas that holds them all."""
    tall, wide = max(pictures, key=lambda p: p.h), max(pictures, key=lambda p: p.w)
    by_square: dict[int, list[_Picture]] = {}
    for p in pictures:
        by_square.setdefault(_step(max(p.h, p.w)), []).append(p)
    chain = ", ".join(f"{s}x{s}: {len(ps)} ({_fill_share(ps, (s, s))} fill)" for s, ps in sorted(by_square.items()))
    return (f"the {len(pictures)} pictures are {_kinds(pictures)}; they are {min(p.h for p in pictures)} to "
            f"{tall.h} pixels high and {min(p.w for p in pictures)} to {wide.w} wide (height x width); the "
            f"tallest is {tall.member} ({tall.h}x{tall.w}), the widest {wide.member} ({wide.h}x{wide.w}). Counted "
            f"by the smallest square of 64, 128, 256, ... that holds each, with the share of fill of an array of "
            f"that class on that canvas: {chain}. The smallest canvas that holds them all is canvas: "
            f"[{tall.h}, {wide.w}], of which {_fill_share(pictures, (tall.h, wide.w))} would be fill")


CLASSES = ("An array whose planes are mostly fill gives crops without a picture: where the share of fill of one "
           "canvas is high, bind one array per size class instead, each with the same urls, glob and where, e.g. "
           "as a chain of squares, canvas: [S, S], skip_fitting: [S/2, S/2], skip_larger: true for the pictures "
           "that fit SxS and not the next smaller square (the smallest class has no skip_fitting, the largest "
           "takes the largest picture's canvas and no skip_larger), so that every picture is in exactly one array")


# ---- the table: its columns and the row of each picture ----

class _Table:
    """A CSV table as text: the header's names, and each data row with the line it ends on."""

    def __init__(self, url: str, separator: str, header: list[str], rows: list[list[str]], lines: list[int]) -> None:
        self.url, self.separator, self.header, self.rows, self.lines = url, separator, header, rows, lines

    def column(self, index: int) -> list[str]:
        return [row[index] for row in self.rows]


def _is_table(url: str) -> bool:
    """Whether the url names the table: its path, or the member it names, ends .csv or .tsv (a query and a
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


def _table(path: Path) -> _Table:
    """The table at `path` (UTF-8, a BOM accepted; separated by commas, semicolons or tabs, quoted cells may hold
    line breaks): a header line, then one row per picture. Names and cells lose the blanks around them. Empty
    lines are passed over; a row with another number of fields than the header raises."""
    if path.stat().st_size > MAX_TABLE:
        raise ValueError(f"it is {path.stat().st_size} bytes, more than the {MAX_TABLE} of a table this snippet "
                         "reads whole")
    data = path.read_bytes()
    if data[:4] == b"PK\x03\x04":
        raise ValueError("it is a zip, not a table")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError(f"it is not UTF-8 text ({e}), so it is not a table this snippet reads") from e
    separator = _separator(text)
    header: list[str] | None = None
    rows: list[list[str]] = []
    lines: list[int] = []
    same: dict[str, str] = {}       # one string per distinct cell: most columns repeat a few values
    reader = csv.reader(StringIO(text, newline=""), delimiter=separator)
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            cells = [same.setdefault(cell, cell) for cell in (cell.strip() for cell in row)]
            if header is None:
                header = cells
            elif len(cells) != len(header):
                raise ValueError(f"line {reader.line_num}: {len(cells)} fields, but the header names {len(header)} "
                                 f"columns ({_more([_show(h) for h in header], LISTED)}); this snippet reads a "
                                 f"table with a header line, separated by {SEPARATORS[separator]} here")
            else:
                rows.append(cells)
                lines.append(reader.line_num)
    except csv.Error as e:
        raise ValueError(f"line {reader.line_num}: not CSV ({e})") from e
    if header is None or not rows:
        raise ValueError("it has no rows under a header line: not a table with one row per picture")
    return _Table("", separator, header, rows, lines)


def _read_table(url: str, io: IO) -> _Table:
    try:
        read = _once(io.fetch(url), _table)
    except ValueError as e:
        raise ValueError(f"{url}: {e}; the urls are the zips that hold the pictures and at most one table, a url "
                         "whose path ends .csv or .tsv") from e
    return _Table(url, read.separator, read.header, read.rows, read.lines)      # the rows are shared, not copied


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
            few.append(f"{_show(name)} ({len(set(values))}: {_counts(values)})")
        else:
            others.append(f"{_show(name)} ({len(set(values))} values, e.g. {_show(values[0])})")
    return (f"the table has {len(table.rows)} rows and {len(table.header)} columns, separated by "
            f"{SEPARATORS[table.separator]}. Columns whose cells name pictures that params.glob matches (a "
            f"member's name, or its end after a '/'), of which params.image_column is one: {_more(names)}. "
            f"Columns of at most {FEW} distinct values, each with its rows: {_more(few)}. The other columns: "
            f"{_more(others)}")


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


class _Rows:
    """The table joined to the pictures: the row of each picture (None for a picture that no row names), and the
    cells of the columns the binding names."""

    def __init__(self, table: _Table, found: list[_Picture], params: dict) -> None:
        self.table, self.found = table, found
        self.named: dict[str, list[int]] = {}       # what a cell may hold -> the pictures it names
        for k, p in enumerate(found):
            parts = p.member.split("/")
            for i in range(len(parts)):             # the whole member name, or its end after any '/'
                self.named.setdefault("/".join(parts[i:]), []).append(k)
        self.image_column = _column(table, params.get("image_column"), "image_column", "each picture's file name",
                                    self.named)
        pins: dict[str, int] = {}
        for key in ("images_without_row", "rows_without_image"):
            pins[key] = params.get(key, 0)
            if not _whole(pins[key], 0):
                raise ValueError(f"params.{key} must be a whole number, 0 or more, got {pins[key]!r}")
        image_name = _show(table.header[self.image_column])

        self.rows: list[list[int]] = [[] for _ in found]    # picture -> the rows that name it
        several: list[str] = []         # cells that name more than one picture
        stray: list[str] = []           # rows that name no picture: the first of them
        strays = 0
        for r, row in enumerate(table.rows):
            cell = row[self.image_column]
            pictures = self.named.get(cell, [])
            if len(pictures) > 1:
                several.append(f"{_show(cell)} (line {table.lines[r]}) names {len(pictures)}, e.g. "
                               f"{found[pictures[0]].name} and {found[pictures[1]].name}")
            elif not pictures:
                strays += 1
                if strays <= EXAMPLES:
                    stray.append(f"{_show(cell)} (line {table.lines[r]})")
            for k in pictures:
                self.rows[k].append(r)
        if several:
            raise ValueError(f"{len(several)} cells of column {image_name} of {table.url} name more than one "
                             f"picture that params.glob matches: {_more(several, EXAMPLES)}. A cell names the "
                             "member it equals or that ends with it after a '/', so file names that several "
                             "folders or zips share need a column with enough of the path, or a glob for one "
                             f"folder; {_offer(table, self.named)}")
        bare = [repr(p.member) for k, p in enumerate(found) if not self.rows[k]]
        if len(bare) != pins["images_without_row"] or strays != pins["rows_without_image"]:
            raise ValueError(
                f"{table.url} and the zip do not name the same pictures as the binding states it: of the "
                f"{len(found)} pictures params.glob matches, {len(bare)} are named by no row of column "
                f"{image_name} (params.images_without_row is {pins['images_without_row']}): "
                f"{_more(bare, EXAMPLES)}; of the {len(table.rows)} rows, {strays} name no such picture "
                f"(params.rows_without_image is {pins['rows_without_image']}): "
                f"{_more(stray)}{f' and {strays - len(stray)} more' if strays > len(stray) else ''}. A picture "
                "without a row has no class (its label plane is 0 throughout) and no value for params.where, "
                "which leaves it out; a row without a picture is not read. Where the columns are the right "
                f"ones, state these numbers in the binding, with the reason; {_offer(table, self.named)}")

    def cells(self, column: int) -> list[str | None]:
        """Each picture's cell of a column, None for a picture without a row. Rows that name one picture must
        agree on it."""
        out: list[str | None] = [None] * len(self.found)
        differ: list[str] = []
        for k, rows in enumerate(self.rows):
            if rows:
                out[k] = self.table.rows[rows[0]][column]
                other = next((r for r in rows[1:] if self.table.rows[r][column] != out[k]), None)
                if other is not None:
                    differ.append(f"{self.found[k].name}: {_show(out[k])} on line {self.table.lines[rows[0]]} and "
                                  f"{_show(self.table.rows[other][column])} on line {self.table.lines[other]}")
        if differ:
            raise ValueError(f"column {_show(self.table.header[column])} of {self.table.url} gives {len(differ)} "
                             f"pictures two values: {_more(differ, EXAMPLES)}. A picture has one, and this "
                             "snippet does not choose between two rows")
        return out

    def where(self, where: object) -> list[bool]:
        """Which pictures `where` keeps: those whose row has, in each column it names, the value or one of the
        values it gives. A picture without a row is not kept."""
        asked = ("params.where is a mapping of a column of the table to the value its pictures have, or to a list "
                 "of such values, as text: {pixel_size_mu: '17.0'}")
        if not isinstance(where, dict) or not where:
            raise ValueError(f"{asked} (got {where!r}); {_offer(self.table, self.named)}")
        keep = [bool(rows) for rows in self.rows]
        for name, wanted in where.items():
            column = _column(self.table, name, "where", "the values to keep pictures by", self.named)
            cells = self.cells(column)
            held = [c for c in cells if c is not None]
            holds = (f"column {_show(self.table.header[column])} gives the {len(held)} pictures that params.glob "
                     f"matches and a row names: {_counts(held, LISTED)}")
            values = wanted if isinstance(wanted, list) else [wanted]
            if not values or not all(isinstance(v, str) for v in values):
                raise ValueError(f"params.where: {name!r}: {wanted!r} is not text or a list of texts (quote a "
                                 f"number as the table writes it: '17.0'); {asked}; {holds}")
            absent = [v for v in values if v.strip() not in set(held)]
            if absent:
                raise ValueError(f"params.where: {name!r}: no picture has {_more([_show(v) for v in absent])}; "
                                 f"{holds}")
            chosen = {v.strip() for v in values}
            keep = [k and c in chosen for k, c in zip(keep, cells)]
        return keep


def _pixel_size(rows: _Rows, name: object, kept: list[int]) -> dict[str, float]:
    """The pixel size of the array's pictures in nm, from a column that holds each picture's in micrometres. The
    pictures of one array must share it."""
    column = _column(rows.table, name, "pixel_size_um_column", "each picture's pixel size in micrometres",
                     rows.named)
    cells = rows.cells(column)
    held = [cells[k] for k in kept if cells[k] is not None]
    holds = (f"column {_show(rows.table.header[column])} gives the array's {len(kept)} pictures: "
             f"{_counts([str(c) for c in held], LISTED)}" + (f" and {len(kept) - len(held)} have no row"
                                                             if len(held) < len(kept) else ""))
    if len(set(held)) != 1 or len(held) < len(kept):
        raise ValueError(f"params.pixel_size_um_column: the pictures of one array must share one pixel size, which "
                         f"is the array's; {holds}. Bind one array per value with params.where, e.g. where: "
                         f"{{{rows.table.header[column]}: {held[0] if held else '...'!r}}}, or leave the param "
                         "out for an array that states no pixel size")
    try:
        um = float(held[0])
    except ValueError:
        um = 0.0
    if not 0 < um < float("inf"):
        raise ValueError(f"params.pixel_size_um_column: {_show(held[0])} is not a pixel size in micrometres, a "
                         f"number above 0; {holds}; {_offer(rows.table, rows.named)}")
    return {"y": um * 1000.0, "x": um * 1000.0}


def _ids(classes: object, values: list[str | None], rows: _Rows, column: int) -> tuple[np.ndarray, dict[str, int]]:
    """Each picture's class id, 0 for a picture without a row, and the mapping of class to id that `classes`
    states: a list of names (ids 1, 2, ... in its order) or a mapping of name to id. Refused: one that is neither,
    and one that leaves out a class a picture has."""
    held = [v for v in values if v is not None]
    whole = sorted(set(rows.table.column(column)))
    name = _show(rows.table.header[column])
    if len(whole) > MAX_CLASSES:
        offer = (f"column {name} has {len(whole)} distinct values in the {len(rows.table.rows)} rows of the "
                 f"table, more than the {MAX_CLASSES} this snippet takes for classes: e.g. "
                 f"{_more([_show(v) for v in whole], FEW)}; {_offer(rows.table, rows.named)}")
    else:
        offer = (f"the {len(set(held))} classes that column {name} of {rows.table.url} gives the pictures "
                 f"params.glob matches are, each with its pictures: {_counts(held)}. The column has {len(whole)} "
                 f"distinct values in all {len(rows.table.rows)} rows of the table, those of the pictures of other "
                 "arrays included; as a list that every array bound to this table can share, sorted as text, it "
                 f"is classes: {json.dumps(whole, ensure_ascii=False)}")
    asked = (f"params.classes is needed: the class names in id order (a list: ids 1, 2, ... in its order) or a "
             f"mapping of each name to its id, a whole number from 1 to {MAX_ID} (0 is the fill around a picture "
             "and a picture without a row); quote a name that YAML would read as a number or as true or false")
    ids: dict[str, int] = {}
    if isinstance(classes, list) and classes:
        pairs = [(c, i + 1) for i, c in enumerate(classes)]
    elif isinstance(classes, dict) and classes:
        pairs = list(classes.items())
    else:
        raise ValueError(f"{asked} (got {classes!r}); {offer}")
    for c, number in pairs:
        if not isinstance(c, (str, int, float)) or isinstance(c, bool) or not _whole(number) or number > MAX_ID:
            raise ValueError(f"params.classes: {c!r}: {number!r} is not a name with an id from 1 to {MAX_ID}; "
                             f"{asked}; {offer}")
        if str(c).strip() in ids:
            raise ValueError(f"params.classes names {str(c).strip()!r} twice")
        ids[str(c).strip()] = number
    counts = Counter(held)
    unnamed = [f"{_show(v)} (x{counts[v]})" for v in sorted(counts) if v not in ids]
    if unnamed:
        raise ValueError(f"params.classes leaves out {len(unnamed)} of the classes: {_more(unnamed)}. A picture "
                         "whose class has no id would be 0, which says it has no class; name every one (a name "
                         f"no picture has is allowed and keeps its id); {offer}")
    return np.array([0 if v is None else ids[v] for v in values], dtype=np.uint16), ids


# ---- the arrays ----

class _Planes:
    """One picture per z plane, each unchanged in the centre of a canvas of `fill`; R, G, B along c where the
    pictures are RGB. A picture is decoded when a region that meets it is read; the last one decoded is kept, so
    the channels and the patches of one picture cost one decoding."""

    def __init__(self, pictures: list[_Picture], canvas: Size, fill: int,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self._pictures, self._canvas, self._fill = pictures, canvas, fill
        axes, dtype = READ[pictures[0].kind]
        self.members = [p.name for p in pictures]           # the picture of each z plane
        self.axes: str = axes
        self.shape: tuple[int, ...] = (len(pictures), *((3,) if "c" in axes else ()), *canvas)
        self.dtype: np.dtype = np.dtype(dtype)
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm     # y and x; z counts pictures
        self.access: str = "plane"      # a PNG is compressed whole: a region that meets a picture costs decoding it
        self._last: tuple[int, np.ndarray] | None = None

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, c, y, x = (region.get(axis, slice(None)) for axis in "zcyx")
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z], c, y, x)     # IndexError when out of range, like numpy
        planes = [self._plane(k, c, y, x) for k in range(len(self._pictures))[z]]
        if not planes:                  # an empty z range, as numpy
            rest = (c, y, x) if "c" in self.axes else (y, x)
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self.shape[1:])[rest].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, c: int | slice, y: int | slice, x: int | slice) -> np.ndarray:
        """The region (c, y, x) of plane k: picture k's pixels where the region meets them, fill elsewhere."""
        (H, W), picture, colour = self._canvas, self._pictures[k], "c" in self.axes
        top, left = (H - picture.h) // 2, (W - picture.w) // 2
        cs, ys, xs = np.arange(3 if colour else 1)[c], np.arange(H)[y], np.arange(W)[x]
        chans, rows, cols = np.atleast_1d(cs), np.atleast_1d(ys), np.atleast_1d(xs)
        on_y, on_x = (rows >= top) & (rows < top + picture.h), (cols >= left) & (cols < left + picture.w)
        out = np.full((len(chans), len(rows), len(cols)), self._fill, self.dtype)
        if len(chans) and on_y.any() and on_x.any():
            pixels = self._decoded(k)
            pixels = pixels if colour else pixels[:, :, None]                               # (y, x, c)
            part = pixels[np.ix_(rows[on_y] - top, cols[on_x] - left, chans)]
            out[np.ix_(np.arange(len(chans)), np.flatnonzero(on_y), np.flatnonzero(on_x))] = np.moveaxis(part, 2, 0)
        index = tuple(0 if np.ndim(asked) == 0 else slice(None) for asked in (cs, ys, xs))
        return out[index] if colour else out[0][index[1:]]

    def _decoded(self, k: int) -> np.ndarray:
        last = self._last
        if last is None or last[0] != k:
            self._last = None           # the picture kept is let go before the next is decoded
            self._last = last = (k, self._pictures[k].pixels())
        return last[1]


class _ClassCanvas:
    """zyx, one plane per picture: the class id of picture k on the pixels picture k occupies in the centre of its
    plane, 0 on the rest (and on the whole plane of a picture without a row)."""

    def __init__(self, pictures: list[_Picture], ids: np.ndarray, classes: dict[str, int], canvas: Size,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self.classes = classes                              # class name -> id, as the binding states it
        self.members = [p.name for p in pictures]           # the picture of each z plane
        self.dtype: np.dtype = np.dtype(np.uint8 if max(classes.values()) <= 255 else np.uint16)
        self.ids = ids.astype(self.dtype)                   # the class id of each z plane's picture, 0 for none
        self._canvas = canvas
        self._h = np.array([p.h for p in pictures])
        self._w = np.array([p.w for p in pictures])
        self._top = (canvas[0] - self._h) // 2              # where the raw has the picture: in the centre
        self._left = (canvas[1] - self._w) // 2
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (len(pictures), *canvas)
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self.access: str = "chunk"                          # every size was read at open: a read touches no file

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        if set(region) - set(self.axes):
            raise KeyError(f"the region names {sorted(set(region) - set(self.axes))}; the axes are {self.axes}")
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        ks, ys, xs = np.arange(self.shape[0])[z], np.arange(self._canvas[0])[y], np.arange(self._canvas[1])[x]
        k, rows, cols = np.atleast_1d(ks), np.atleast_1d(ys), np.atleast_1d(xs)     # IndexError as numpy raises it
        top, left = self._top[k][:, None], self._left[k][:, None]
        on_y = (rows[None, :] >= top) & (rows[None, :] < top + self._h[k][:, None])     # (planes, rows)
        on_x = (cols[None, :] >= left) & (cols[None, :] < left + self._w[k][:, None])   # (planes, columns)
        out = (on_y[:, :, None] & on_x[:, None, :]) * self.ids[k][:, None, None]
        return out[tuple(0 if np.ndim(a) == 0 else slice(None) for a in (ks, ys, xs))]


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    canvas, count, skip_larger, fitting = p.get("canvas"), p.get("count"), p.get("skip_larger", False), \
        p.get("skip_fitting")
    fill, label = p.get("fill", 0), "class_column" in p
    if canvas is not None and not _size(canvas):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    skip_fitting: list[list[int]] = [] if fitting is None else [fitting] if _size(fitting) else fitting
    if not isinstance(skip_fitting, list) or not all(_size(s) for s in skip_fitting) or fitting == []:
        raise ValueError(f"params.skip_fitting must be [height, width], two positive whole numbers, or a list of "
                         f"such sizes, got {fitting!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if not _whole(fill, 0):
        raise ValueError(f"params.fill must be a whole number, 0 or more, got {fill!r}")
    tables = [u for u in src.urls if _is_table(u)]
    zips = [u for u in src.urls if not _is_table(u)]
    if len(tables) > 1 or not zips:
        raise ValueError(f"{NAME} takes the zips that hold the pictures and at most one table, a url whose path "
                         f"ends .csv or .tsv (a plain url or a zip member); got {list(src.urls)}")
    for_table = [key for key in ("image_column", "class_column", "classes", "images_without_row",
                                 "rows_without_image", "where", "pixel_size_um_column") if key in p]
    if not tables and for_table:
        raise ValueError(f"params.{', params.'.join(for_table)}: only with a table, and none of the urls is one (a "
                         f"url whose path ends .csv or .tsv): got {list(src.urls)}. Without a table the array is "
                         "the pictures (no class_column, classes, where or pixel_size_um_column)")
    if label and "fill" in p:
        raise ValueError("params.fill is the raw's: around a picture a label is 0, whatever the raw's fill is")
    if "classes" in p and not label:
        raise ValueError("params.classes is a label's, with params.class_column: the column of the table that "
                         "holds each picture's class. Without class_column the array is the pictures")

    found = _matched(zips, p.get("glob"), io)
    rows = _Rows(_read_table(tables[0], io), found, p) if tables else None
    values: list[str | None] = []
    ids, names = np.zeros(len(found), np.uint16), {}
    if rows is not None and label:
        column = _column(rows.table, p["class_column"], "class_column", "each picture's class", rows.named)
        values = rows.cells(column)
        ids, names = _ids(p.get("classes"), values, rows, column)
    keep = rows.where(p["where"]) if rows is not None and "where" in p else [True] * len(found)
    chosen = [k for k in range(len(found)) if keep[k]]
    if not chosen:
        raise ValueError("params.where keeps none of the pictures params.glob matches")
    asked = [found[k] for k in chosen]
    told = "the pictures params.glob matches" + (" and params.where keeps" if "where" in p else "")

    if canvas is None:
        raise ValueError(f"params.canvas is needed: [height, width] of every plane. Of {told}, {_sizes(asked)}. "
                         f"{CLASSES}")
    H, W = canvas
    larger = [q for q in asked if q.h > H or q.w > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of {told} are larger than params.canvas {H}x{W}, e.g. {larger[0].name} "
                         f"({larger[0].h}x{larger[0].w}). Nothing is cropped: give a canvas that holds them, or "
                         f"skip_larger: true to leave them to another array. Of {told}, {_sizes(asked)}. {CLASSES}")
    kept = [k for k in chosen if found[k].h <= H and found[k].w <= W
            and not any(found[k].h <= s[0] and found[k].w <= s[1] for s in skip_fitting)]
    if not kept:
        raise ValueError(f"no picture is left: of {told}, {len(larger)} are larger than params.canvas {H}x{W} and "
                         f"the others fit params.skip_fitting {fitting}; {_sizes(asked)}")
    pictures = [found[k] for k in kept]
    if count is not None and count != len(kept):
        raise ValueError(f"params.count is {count}, but the urls, params.glob, params.where and the size params "
                         f"choose {len(kept)} pictures (of {len(found)} the glob matches), of which "
                         f"{_fill_share(pictures, (H, W))} of the array would be fill")
    kinds = {q.kind for q in pictures}
    if len(kinds) != 1 or not kinds <= set(READ):
        raise ValueError(f"the array's {len(pictures)} pictures are {_kinds(pictures)}. This snippet reads grey "
                         "PNGs (zyx) and RGB PNGs (zcyx) of 8 or 16 bits, and the pictures of one array are of "
                         "one kind: bind one array per kind, by a glob or a params.where that tells them apart")
    voxel = _pixel_size(rows, p["pixel_size_um_column"], kept) if rows is not None and "pixel_size_um_column" in p \
        else None
    if label:
        return _ClassCanvas(pictures, ids[kept], names, (H, W), voxel)
    limit = int(np.iinfo(READ[pictures[0].kind][1]).max)
    if fill > limit:
        raise ValueError(f"params.fill {fill} is above {limit}, the largest value of the pictures' type "
                         f"({_kind(pictures[0].kind)})")
    return _Planes(pictures, (H, W), fill, voxel)
