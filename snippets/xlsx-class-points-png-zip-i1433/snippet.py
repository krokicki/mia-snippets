"""A label only: the class points that one Excel workbook lists for a whole set of PNG pictures, the workbook and
the pictures members of the same zip.

One sheet of the workbook (`params.table`, an .xlsx member) has a header row and one point per row below it: the
file name of the picture the point is on, a class code, and the point's x and y in that picture's pixels. The
planes are the pictures `params.glob` matches, in member name order as strings, one picture per z plane (zyx,
uint8); with `params.masks` only the pictures that have the mask member it names, which is how
png-zip-canvas-stem-paired-masks-i947 chooses and orders the planes of its picture array, so plane k of this label
lies on plane k of that array. Every plane is `params.canvas` (height, width) with the picture in its centre, as
that reader places it.

A point marks the one pixel that holds it, with the id `params.classes` gives its class code; every other pixel is
0. A points table, not masks.

`open_array` reads the zip's directory and the workbook; a plane reads the first bytes of its picture, for its
size.
"""
import math
import posixpath
import struct
import zipfile
import zlib
from collections import Counter
from fnmatch import fnmatchcase
from io import BytesIO
from typing import BinaryIO, Callable
from xml.parsers import expat

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
STEM = "{stem}"                 # in params.masks: a picture's file name without its extension
HEAD = 64                       # bytes of a member that hold a PNG's signature and IHDR chunk
LISTED = 12                     # names, folders or rows an error lists
WORKBOOK_MAX = 64 << 20         # bytes of the .xlsx: a points table is some hundred kB
PART_MAX = 256 << 20            # bytes of one part's XML, inflated
SHEET_ROWS = 1_048_576          # Excel's last row
TEXT_CELLS = ("s", "str", "inlineStr")      # shared string, a formula's string, a string in the cell itself
COLUMNS = ("image_column", "class_column", "x_column", "y_column")
SAME_PIXEL = ("error", "first", "last", "none")

Attrs = dict[str, str]
Cell = float | str              # a number; any other filled cell as its text


# ------------------------------------------------------------------------------------------------------ the zip

class _Zip:
    """One zip read by range: its directory, and members inflated and CRC-checked by `zipfile`."""

    def __init__(self, url: str, io: IO):
        self.url = url
        try:
            try:
                self._zip = zipfile.ZipFile(io.open(url))       # read by range, in io's cached blocks
            except NeedsFetch:                                  # a server without Range
                self._zip = zipfile.ZipFile(io.fetch(url))
        except zipfile.BadZipFile as e:
            raise ValueError(f"{url}: not a zip ({e}); the url is the zip that holds the pictures and the "
                             "workbook") from None
        self.names = sorted(i.filename for i in self._zip.infolist() if not i.is_dir())

    def name(self, member: str) -> str:
        return f"{self.url}::{member}"

    def size(self, member: str) -> int:
        return self._zip.getinfo(member).file_size

    def read(self, member: str) -> bytes:
        return self._zip.read(member)

    def head(self, member: str) -> bytes:
        """The first HEAD bytes of a member; of a deflated one no more is inflated than that takes."""
        with self._zip.open(member) as f:
            return f.read(HEAD)


def _base(member: str) -> str:
    return member.rpartition("/")[2]


def _stem(member: str) -> str:
    """A member's file name without folders and without its last extension."""
    file = _base(member)
    return file.rpartition(".")[0] or file


def _some(names: list[str], limit: int = LISTED) -> str:
    return ", ".join(repr(n) for n in names[:limit]) + (f", ... ({len(names)} in all)" if len(names) > limit else "")


def _folders(z: _Zip) -> str:
    """What a zip offers a glob, a masks pattern and a table: its folders, each with its number of files by
    extension and one file name, the folders with most files first."""
    found: dict[str, tuple[Counter, str]] = {}
    for n in z.names:
        folder, _, file = n.rpartition("/")
        counts, _ = found.setdefault(folder + "/" if folder else "(top level)", (Counter(), file))
        counts["." + file.rpartition(".")[2].lower() if "." in file.strip(".") else "(no extension)"] += 1
    # macOS sidecar folders last: their files have the pictures' names and are not pictures
    order = sorted(found, key=lambda d: (d.startswith("__MACOSX/"), -sum(found[d][0].values()), d))
    lines = [f"{d} ({', '.join(f'{c} {e}' for e, c in found[d][0].most_common(4))}, e.g. {found[d][1]!r})"
             for d in order[:LISTED]]
    return "; ".join(lines) + (f"; and {len(order) - LISTED} more folders" if len(order) > LISTED else "")


def _picture_size(z: _Zip, member: str) -> tuple[int, int]:
    """(height, width) of a PNG member, from its IHDR chunk."""
    data = z.head(member)
    if data[:8] != PNG:
        raise ValueError(f"{z.name(member)} is not a PNG (starts {data[:8]!r}); the pictures this label lies on "
                         "are PNG members")
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise ValueError(f"{z.name(member)}: a PNG cut short or without an IHDR chunk")
    width, height = struct.unpack(">II", data[16:24])
    return height, width


# ------------------------------------------------------------------------------------------------ the workbook

def _local(name: str) -> str:
    """An element's or attribute's name without its namespace (transitional and strict OOXML differ only there)."""
    return name.rpartition(" ")[2]


def _parse(stream: BinaryIO, what: str, start: Callable[[str, Attrs], None],
           end: Callable[[str], None] | None = None, text: Callable[[str], None] | None = None) -> None:
    """One XML part through expat, as a stream. A part with a DOCTYPE is refused: OOXML has none, and entity
    definitions are how an XML file is made to grow."""
    def doctype(*_: object) -> None:
        raise ValueError(f"{what}: the XML declares a DOCTYPE, which no part of an Excel workbook has")

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler = lambda name, attrs: start(_local(name), {_local(k): v for k, v in attrs.items()})
    if end is not None:
        parser.EndElementHandler = lambda name: end(_local(name))
    if text is not None:
        parser.CharacterDataHandler = text
    try:
        while chunk := stream.read(1 << 16):
            parser.Parse(chunk, False)
        parser.Parse(b"", True)
    except expat.ExpatError as e:
        raise ValueError(f"{what}: not well-formed XML: {e}") from None


def _part(book: zipfile.ZipFile, name: str, url: str) -> BinaryIO:
    try:
        info = book.getinfo(name)
    except KeyError:
        raise ValueError(f"{url}: the workbook has no part {name!r}; its parts are "
                         f"{[n[:60] for n in book.namelist()[:30]]}") from None
    if info.file_size > PART_MAX:
        raise ValueError(f"{url}: part {name!r} is {info.file_size} bytes of XML, more than {PART_MAX}")
    return book.open(info)


def _relations(book: zipfile.ZipFile, part: str, url: str) -> dict[str, tuple[str, str]]:
    """{relationship id: (type, target part)} of `part` ('' for the package itself)."""
    folder, base = posixpath.split(part)
    found: dict[str, tuple[str, str]] = {}

    def start(name: str, attrs: Attrs) -> None:
        if name == "Relationship" and attrs.get("TargetMode") != "External":
            target = attrs.get("Target", "")
            path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
            found[attrs.get("Id", "")] = (attrs.get("Type", ""), path)

    rels = posixpath.join(folder, "_rels", base + ".rels")
    with _part(book, rels, url) as fh:
        _parse(fh, f"{url}::{rels}", start)
    return found


def _sheets(book: zipfile.ZipFile, url: str) -> tuple[list[tuple[str, str]], str | None]:
    """((name, part) of the workbook's worksheets, in the order of its tabs; the part of its shared strings).
    Chart sheets are not listed."""
    main = [path for kind, path in _relations(book, "", url).values() if kind.endswith("/officeDocument")]
    if len(main) != 1:
        raise ValueError(f"{url}: a zip, but not an Excel workbook: its _rels/.rels names {len(main)} office "
                         "documents")
    tabs: list[tuple[str, str]] = []

    def start(name: str, attrs: Attrs) -> None:
        if name == "sheet":
            tabs.append((attrs.get("name", ""), attrs.get("id", "")))

    with _part(book, main[0], url) as fh:
        _parse(fh, f"{url}::{main[0]}", start)
    rels = _relations(book, main[0], url)
    strings = [path for kind, path in rels.values() if kind.endswith("/sharedStrings")]
    sheets = [(name, rels[rid][1]) for name, rid in tabs if rid in rels and rels[rid][0].endswith("/worksheet")]
    return sheets, strings[0] if strings else None


def _shared_strings(book: zipfile.ZipFile, part: str, url: str) -> list[str]:
    """The workbook's shared strings in the order cells count them, from 0. A string in several runs of rich
    text is their texts joined; its phonetic reading (rPh) is not part of it."""
    found: list[str] = []
    state = {"phonetic": 0, "in_t": 0}
    parts: list[str] = []

    def start(name: str, attrs: Attrs) -> None:
        if name == "si":
            parts.clear()
        elif name == "rPh":
            state["phonetic"] += 1
        elif name == "t" and not state["phonetic"]:
            state["in_t"] = 1

    def text(data: str) -> None:
        if state["in_t"]:
            parts.append(data)

    def end(name: str) -> None:
        if name == "t":
            state["in_t"] = 0
        elif name == "rPh":
            state["phonetic"] -= 1
        elif name == "si":
            found.append("".join(parts))

    with _part(book, part, url) as fh:
        _parse(fh, f"{url}::{part}", start, end, text)
    return found


def _column(ref: str) -> int:
    """The column of a cell reference, from 1: 'B7' is 2, 'AA1' is 27; 0 when it has none."""
    col = 0
    for ch in ref:
        if not "A" <= ch <= "Z":
            break
        col = col * 26 + ord(ch) - 64
    return col


def _letters(col: int) -> str:
    out = ""
    while col > 0:
        col, rem = divmod(col - 1, 26)
        out = chr(65 + rem) + out
    return out


class _SheetRows:
    """Handlers that collect the filled cells of a worksheet, row by row: a number as a float, any other filled
    cell as its text. A row without a filled cell is passed over."""

    def __init__(self, what: str, strings: list[str] | None) -> None:
        self.what, self._strings = what, strings
        self.rows: list[tuple[int, dict[int, Cell]]] = []   # (the sheet's row number, {column from 1: its cell})
        self._in_data = False
        self._row, self._col = 0, 0
        self._cells: dict[int, Cell] = {}
        self._type = "n"
        self._value: list[str] | None = None                # the text of the <v> (or inline <t>) being read
        self._parts: list[str] = []

    def start(self, name: str, attrs: Attrs) -> None:
        if name == "sheetData":
            self._in_data = True
        elif not self._in_data:
            return
        elif name == "row":
            last = self._row
            try:
                self._row = int(attrs["r"]) if "r" in attrs else last + 1
            except ValueError:
                raise ValueError(f"{self.what}: a row numbered {attrs['r'][:20]!r} after row {last}") from None
            if not last < self._row <= SHEET_ROWS:
                raise ValueError(f"{self.what}: row {self._row} follows row {last}; the rows of a sheet are "
                                 f"numbered upwards, 1 to {SHEET_ROWS}")
            self._col, self._cells = 0, {}
        elif name == "c":
            self._col = _column(attrs.get("r", "")) or self._col + 1
            self._type, self._parts = attrs.get("t", "n"), []
        elif name in ("v", "t"):
            self._value = []

    def text(self, data: str) -> None:
        if self._value is not None:
            self._value.append(data)

    def end(self, name: str) -> None:
        if name == "sheetData":
            self._in_data = False
        elif not self._in_data:
            return
        elif name in ("v", "t") and self._value is not None:
            self._parts.append("".join(self._value))
            self._value = None
        elif name == "c":
            value = "".join(self._parts)
            if value.strip():
                self._cells[self._col] = self._cell(value)
        elif name == "row" and self._cells:
            self.rows.append((self._row, self._cells))

    def _cell(self, value: str) -> Cell:
        if self._type == "n":
            try:
                number = float(value)
            except ValueError:
                number = math.nan
            return number if math.isfinite(number) else value
        if self._type != "s":
            return value
        try:
            if self._strings is None:
                raise IndexError
            return self._strings[range(len(self._strings))[int(value)]]
        except (ValueError, IndexError):
            have = "no shared strings" if self._strings is None else f"{len(self._strings)} shared strings"
            raise ValueError(f"{self.what}: cell {_letters(self._col)}{self._row} is shared string number "
                             f"{value[:20]!r}, and the workbook has {have}") from None


class _Table:
    """One sheet with a header row. The first filled row is the header: each of its text cells names its column.
    Every later filled row is one point."""

    def __init__(self, what: str, rows: list[tuple[int, dict[int, Cell]]]) -> None:
        self.what = what
        self.header_row, head = rows[0]
        self.names = {col: cell.strip() for col, cell in sorted(head.items()) if isinstance(cell, str) and cell.strip()}
        self.rows = rows[1:]
        self._head = head

    def cells(self, col: int) -> list[Cell]:
        return [row[col] for _, row in self.rows if col in row]

    def offered(self) -> str:
        """What the sheet offers the column params: its header's names, and what each column holds."""
        lines = []
        for col, name in self.names.items():
            cells = self.cells(col)
            numbers = [c for c in cells if isinstance(c, float)]
            texts = Counter(c for c in cells if isinstance(c, str))
            holds = []
            if numbers:
                whole = "whole numbers" if all(n == int(n) for n in numbers) else "numbers"
                holds.append(f"{len(numbers)} {whole}, {min(numbers):g} to {max(numbers):g}")
            if texts and len(texts) <= LISTED:
                holds.append(f"{sum(texts.values())} texts, {len(texts)} different: "
                             + ", ".join(f"{t[:40]!r} x{n}" for t, n in texts.most_common()))
            elif texts:
                holds.append(f"{sum(texts.values())} texts, {len(texts)} different, e.g. "
                             + ", ".join(repr(t[:60]) for t in list(texts)[:3]))
            lines.append(f"{name[:60]!r} (column {_letters(col)}: {'; '.join(holds) or 'no cells'})")
        last = max((col for _, row in self.rows for col in row), default=0)
        bare = [f"{_letters(col)} ({len(self.cells(col))} cells, e.g. {str(self.cells(col)[0])[:30]!r})"
                for col in range(1, last + 1) if col not in self.names and self.cells(col)]
        unnamed = (f". Columns without a name in the header are not read: {', '.join(bare[:LISTED])}" if bare else "")
        not_text = [f"{_letters(col)}{self.header_row} = {cell!r}" for col, cell in sorted(self._head.items())
                    if col not in self.names]
        odd = (f". Cells of the header row that are not text name no column: {', '.join(not_text[:LISTED])}"
               if not_text else "")
        return (f"{self.what} has its header in row {self.header_row}, the first filled row, and {len(self.rows)} "
                f"filled rows below it, one point each. The header names {len(self.names)} columns: "
                f"{'; '.join(lines)}{unnamed}{odd}")


def _table(z: _Zip, member: str, sheet: object) -> _Table:
    url = z.name(member)
    if z.size(member) > WORKBOOK_MAX:
        raise ValueError(f"{url}: {z.size(member)} bytes, more than {WORKBOOK_MAX}: not a points table")
    try:
        book = zipfile.ZipFile(BytesIO(z.read(member)))
    except zipfile.BadZipFile as e:
        raise ValueError(f"{url}: not an .xlsx workbook, which is a zip ({e}). Only .xlsx is read (not .xls, "
                         ".csv)") from None
    with book:
        try:
            sheets, strings_part = _sheets(book, url)
            names = [name for name, _ in sheets]
            if sheet is None and len(sheets) == 1:
                name, part = sheets[0]
            elif isinstance(sheet, str) and names.count(sheet) == 1:
                name, part = sheets[names.index(sheet)]
            else:
                asked = "params.sheet is not set" if sheet is None else f"params.sheet is {sheet!r}"
                raise ValueError(f"{url}: {asked} and the workbook has {len(sheets)} worksheet(s), named "
                                 f"{[n[:60] for n in names[:40]]}; params.sheet names the one that holds the "
                                 "points (it may be left out when there is one)")
            strings = _shared_strings(book, strings_part, url) if strings_part is not None else None
            rows = _SheetRows(f"{url} (sheet {name!r})", strings)
            with _part(book, part, url) as fh:
                _parse(fh, f"{url}::{part}", rows.start, rows.end, rows.text)
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:     # a part whose CRC or deflate stream is wrong
            raise ValueError(f"{url}: a damaged workbook: {e}") from None
    if len(rows.rows) < 2:
        raise ValueError(f"{url}: sheet {name!r} has {len(rows.rows)} filled row(s): a header row and at least "
                         "one point below it are needed")
    return _Table(rows.what, rows.rows)


# ---------------------------------------------------------------------------------------------------- the label

class _Points:
    """zyx uint8: plane k is the canvas with picture k in its centre, 0 everywhere but at the pixels of the
    picture's points, each of which holds its class id."""
    axes = "zyx"
    dtype = np.dtype(np.uint8)
    voxel_size_nm = None        # the workbook states no pixel size, and the pictures' is the picture array's to say
    access = "plane"            # a region of a plane costs the first bytes of that plane's picture, for its size

    def __init__(self, z: _Zip, pictures: list[str], canvas: tuple[int, int],
                 points: list[list[tuple[int, int, int, int]]]):
        self._zip = z
        self._pictures = pictures       # the member of each plane
        self._canvas = canvas
        self._points = points           # per plane: (row down the picture, column, class id, the sheet's row number)
        self.shape = (len(pictures), *canvas)
        self._last: tuple[int, np.ndarray] | None = None

    def _build(self, k: int) -> np.ndarray:
        z, member = self._zip, self._pictures[k]
        (H, W), (h, w) = self._canvas, _picture_size(z, member)
        if h > H or w > W:
            raise ValueError(f"{z.name(member)}: the picture is {h}x{w} (height x width), larger than "
                             f"params.canvas {H}x{W}; give the canvas of the picture array this label pairs with, "
                             "which holds its largest picture")
        top, left = (H - h) // 2, (W - w) // 2      # the picture is centred, as its reader places it
        plane = np.zeros(self._canvas, self.dtype)
        for y, x, value, row in self._points[k]:
            if y >= h or x >= w:
                raise ValueError(f"{z.name(member)}: row {row} of the table puts a point at column {x}, row {y} "
                                 f"of this picture, which is {w} wide and {h} high (pixels 0 to {w - 1} and 0 to "
                                 f"{h - 1}). Are params.x_column and params.y_column exchanged, or is "
                                 "params.origin wrong?")
            plane[top + y, left + x] = value
        return plane

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:
            self._last = (k, self._build(k))
        return self._last[1]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        idx = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(len(self._pictures))[z])[idx]      # IndexError when out of range, like numpy
        planes = [self._plane(k)[idx] for k in range(len(self._pictures))[z]]
        if not planes:          # an empty z range, as numpy
            return np.empty((0, *np.empty(self._canvas, self.dtype)[idx].shape), self.dtype)
        return np.stack(planes)


def _fits(template: object) -> bool:
    """Whether `template` is a params.masks: a member name from the zip's root, folders without wildcards, then a
    file name with {stem} once and no wildcard."""
    if not isinstance(template, str):
        return False
    *steps, file = template.split("/")
    return (file.count(STEM) == template.count(STEM) == 1 and not set(template.replace(STEM, "")) & set("*?[{}")
            and not any(s in ("", ".", "..") for s in steps))


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _code(cell: Cell) -> str:
    """A class cell as the text `params.classes` names it by: a whole number without its '.0'."""
    if isinstance(cell, float):
        return str(int(cell)) if cell == int(cell) else f"{cell:g}"
    return cell.strip()


def _counts(codes: list[str], limit: int = 40) -> str:
    """The different codes with their numbers of rows, the most frequent first."""
    found = Counter(codes).most_common()
    return (", ".join(f"{c[:40]!r} x{n}" for c, n in found[:limit])
            + (f", ... ({len(found)} different codes in all: is this the column of the classes?)"
               if len(found) > limit else ""))


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    glob, template, canvas, member = p.get("glob"), p.get("masks"), p.get("canvas"), p.get("table")
    classes, origin, same_pixel = p.get("classes"), p.get("origin", 0), p.get("same_pixel", "error")
    if glob is not None and (not isinstance(glob, str) or not glob):
        raise ValueError(f"params.glob must be a member name pattern such as 'pictures/*.png', got {glob!r}")
    if template is not None and not _fits(template):
        raise ValueError("params.masks must be the member name of a picture's mask, from the zip's root: folders "
                         "without wildcards, then a file name with {stem} once, standing for the picture's file "
                         f"name without extension, and no wildcard, such as 'masks/{{stem}}_mask.png'; got "
                         f"{template!r}. Give it only where the picture array's binding gives it")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2
                                   and all(_whole(v) and v > 0 for v in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {canvas!r}")
    if member is not None and (not isinstance(member, str) or not member):
        raise ValueError(f"params.table must be the member name of the .xlsx workbook in the zip, got {member!r}")
    for key in COLUMNS:
        if p.get(key) is not None and (not isinstance(p[key], str) or not p[key].strip()):
            raise ValueError(f"params.{key} must be a column's name as the sheet's header writes it (quote one "
                             f"that YAML reads as a number or a boolean), got {p[key]!r}")
    if classes is not None and not (isinstance(classes, dict) and classes
                                    and all(_whole(v) and v <= 255 for v in classes.values())):
        raise ValueError("params.classes must be a mapping of the class codes of params.class_column to ids, whole "
                         f"numbers from 0 to 255 (0: the points of that class are not drawn), got {classes!r}")
    if not _whole(origin):
        raise ValueError("params.origin must be the whole number the table gives the picture's first row and "
                         f"column: 0, or 1 for a table that counts pixels from 1; got {origin!r}")
    if same_pixel not in SAME_PIXEL:
        raise ValueError(f"params.same_pixel must be one of {', '.join(SAME_PIXEL)}; got {same_pixel!r}")
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError("the url names one zip, which holds the pictures and the workbook; the pattern for the "
                         "pictures goes in params.glob and the workbook's member name in params.table. Got "
                         f"{list(src.urls)}")
    z = _Zip(src.urls[0], io)

    # the planes: the pictures the glob matches, with params.masks those that have their mask, in member name order
    matched = [n for n in z.names if fnmatchcase(n, glob or "")]
    if not matched:
        what = "params.glob is missing" if not glob else f"no member of {z.url} matches params.glob {glob!r}"
        raise ValueError(f"{what}. params.glob is a pattern over the member names for the pictures the points are "
                         "on (fnmatch; `*` also crosses `/`), such as '<folder>/*.png': the glob of the picture "
                         f"array this label pairs with. {z.url} holds: {_folders(z)}")
    pictures = matched
    if template is not None:
        members = set(z.names)
        pictures = [n for n in matched if template.replace(STEM, _stem(n)) in members]
        if not pictures:
            raise ValueError(f"params.masks {template!r} finds no mask for any of the {len(matched)} pictures "
                             f"params.glob {glob!r} chooses: the first picture is {matched[0]!r}, so its mask "
                             f"would be {template.replace(STEM, _stem(matched[0]))!r}. {z.url} holds: {_folders(z)}")
    if canvas is None:
        h, w = _picture_size(z, pictures[0])
        raise ValueError(f"params.canvas is missing: [height, width] of every plane, the canvas of the picture "
                         f"array this label pairs with. The first of the {len(pictures)} pictures, "
                         f"{pictures[0]!r}, is {h}x{w} (height x width); the others' sizes were not read")
    by_base: dict[str, str] = {}
    for n in matched:
        if by_base.setdefault(_base(n), n) != n:
            raise ValueError(f"{z.url}: {by_base[_base(n)]!r} and {n!r} have the same file name, by which the "
                             "table names a picture; choose pictures with different file names with params.glob")
    stems = Counter(_stem(n) for n in matched)
    by_stem = {_stem(n): n for n in matched if stems[_stem(n)] == 1}

    # the table
    if member is None or member not in z.names:
        books = [n for n in z.names if n.lower().endswith(".xlsx")]
        what = "params.table is missing" if member is None else f"{z.url} has no member {member!r}"
        raise ValueError(f"{what}. params.table is the member name of the .xlsx workbook that lists the points. "
                         f"The zip's .xlsx members: {_some(books) if books else 'none'}. {z.url} holds: "
                         f"{_folders(z)}")
    table = _table(z, member, p.get("sheet"))
    col_of = {name: col for col, name in table.names.items()}
    twice = [name for name, n in Counter(table.names.values()).items() if n > 1]
    unset = [key for key in COLUMNS if p.get(key) is None]
    unknown = [f"params.{key} {p[key]!r}" for key in COLUMNS if p.get(key) is not None
               and (p[key].strip() not in col_of or p[key].strip() in twice)]
    if unset or unknown:
        said = "; ".join(([f"not given: {', '.join('params.' + key for key in unset)}"] if unset else [])
                         + ([f"not the name of one column of the header: {', '.join(unknown)}"] if unknown else []))
        raise ValueError(f"the columns of the table are named by params.image_column (the file name of the "
                         "picture a point is on), params.class_column (its class code), params.x_column (the "
                         "point's distance from the picture's left edge in pixels, the column of its pixel) and "
                         f"params.y_column (its distance down from the top edge, the row of its pixel); {said}. "
                         f"{table.offered()}")
    image_col, class_col, x_col, y_col = (col_of[p[key].strip()] for key in COLUMNS)
    empty = [f"row {r}: {', '.join(_letters(c) for c in (image_col, class_col, x_col, y_col) if c not in row)}"
             for r, row in table.rows if not {image_col, class_col, x_col, y_col} <= set(row)]
    if empty:
        raise ValueError(f"{table.what}: {len(empty)} filled rows lack a cell in a column of the point ("
                         f"{'; '.join(empty[:LISTED])}{', ...' if len(empty) > LISTED else ''}); every filled row "
                         f"below the header is one point. {table.offered()}")

    # a row is the picture's whose file name its image cell holds, or else whose file name without extension
    plane_of = {n: k for k, n in enumerate(pictures)}
    rows: list[tuple[int, int, dict[int, Cell]]] = []       # (plane, the sheet's row number, cells) of rows on planes
    strangers: Counter = Counter()
    passed = 0
    for r, row in table.rows:
        name = _code(row[image_col])
        picture = by_base.get(name) or by_stem.get(name)
        if picture is None:
            strangers[name] += 1
        elif picture in plane_of:
            rows.append((plane_of[picture], r, row))
        else:
            passed += 1         # a picture without the mask params.masks names: no plane of the picture array either
    if strangers:
        raise ValueError(f"{table.what}: {sum(strangers.values())} of the {len(table.rows)} rows hold, in column "
                         f"{p['image_column']!r}, {len(strangers)} different names that are the file name (with "
                         f"or without its extension) of none of the {len(matched)} pictures params.glob {glob!r} "
                         f"chooses: {', '.join(f'{n[:80]!r} x{c}' for n, c in strangers.most_common(LISTED))}"
                         f"{', ...' if len(strangers) > LISTED else ''}. The pictures' file names are "
                         f"{_some([_base(n) for n in matched], 4)}. Is params.image_column the column of the "
                         "picture names, and does params.glob choose every picture the table lists?")
    if not rows:
        raise ValueError(f"{table.what}: none of the {len(table.rows)} rows is on one of the {len(pictures)} "
                         f"pictures that have the mask params.masks {template!r} names ({passed} rows are on "
                         "pictures without one)")

    # the class ids
    codes = [_code(row[class_col]) for _, _, row in rows]
    ids = {str(k).strip(): v for k, v in (classes or {}).items()}
    if classes is None or set(codes) - set(ids):
        what = ("params.classes is missing" if classes is None else
                f"params.classes has no id for {_some(sorted(set(codes) - set(ids)))}")
        every = [_code(row[class_col]) for _, row in table.rows]
        raise ValueError(f"{what}. params.classes maps every class code of column {p['class_column']!r} to the id "
                         "its points' pixels hold, a whole number from 1 to 255 (0: the points of that class are "
                         f"not drawn; two codes may share an id), e.g. {{{codes[0]!r}: 1}}. The codes of the "
                         f"{len(rows)} rows on the {len(pictures)} pictures of the array: {_counts(codes)}"
                         + ("" if len(every) == len(codes) else f"; of all {len(every)} rows: {_counts(every)}"))

    # the pixels
    def pixel(cell: Cell) -> int | None:
        return int(cell) - origin if isinstance(cell, float) and cell == int(cell) else None

    H, W = canvas
    spots = [(k, pixel(row[y_col]), pixel(row[x_col]), ids[code], r) for (k, r, row), code in zip(rows, codes)]
    odd = [f"row {r}: x {row[x_col]!r}, y {row[y_col]!r}" for (k, r, row), s in zip(rows, spots)
           if s[1] is None or s[2] is None]
    if odd:
        raise ValueError(f"{table.what}: {len(odd)} rows give an x or a y that is not a whole number "
                         f"({'; '.join(odd[:LISTED])}{', ...' if len(odd) > LISTED else ''}). This snippet reads "
                         "points given as whole pixels, the column and the row of the pixel that holds the "
                         f"point; it rounds nothing. {table.offered()}")
    outside = [s for s in spots if not (0 <= s[1] < H and 0 <= s[2] < W)]
    if outside:
        ys, xs = [s[1] for s in spots], [s[2] for s in spots]
        shown = "; ".join(f"row {r}: column {x}, row {y} on {_base(pictures[k])!r}" for k, y, x, _, r in outside[:3])
        raise ValueError(f"{table.what}: {len(outside)} of {len(spots)} points lie outside params.canvas {H}x{W} "
                         f"(height x width), e.g. {shown}. With params.origin {origin} subtracted, column "
                         f"{p['x_column']!r} gives pixel columns {min(xs)} to {max(xs)} (the canvas has 0 to "
                         f"{W - 1}) and column {p['y_column']!r} gives pixel rows {min(ys)} to {max(ys)} (0 to "
                         f"{H - 1}). Are params.x_column and params.y_column exchanged, is params.origin wrong "
                         "(1 for a table that counts pixels from 1), or is the canvas not the picture array's?")

    # two rows on one pixel: the same id is one point; different ids are the binding's to decide (same_pixel)
    at: dict[tuple[int, int, int], list[tuple[int, int, str]]] = {}
    for (k, y, x, value, r), code in zip(spots, codes):
        if value:               # id 0: the class is not drawn
            at.setdefault((k, y, x), []).append((value, r, code))
    clashes = {key: found for key, found in at.items() if len({value for value, _, _ in found}) > 1}
    if clashes and same_pixel == "error":
        shown = "; ".join(f"{_base(pictures[k])!r} column {x}, row {y}: "
                          + " and ".join(f"{code!r} (row {r})" for _, r, code in found)
                          for (k, y, x), found in sorted(clashes.items(), key=lambda item: item[1][0][1])[:LISTED])
        raise ValueError(f"{table.what}: {len(clashes)} pixels are given two or more rows with different class "
                         f"ids, and a pixel holds one: {shown}{'; ...' if len(clashes) > LISTED else ''}. (A "
                         f"further {sum(len(f) > 1 for f in at.values()) - len(clashes)} pixels are given several "
                         "rows of one id, which are one point.) Say with params.same_pixel what such a pixel "
                         "holds: 'first', the id of the first of its rows in the sheet; 'last', that of the last; "
                         "'none', 0, the pixel left unmarked")
    points: list[list[tuple[int, int, int, int]]] = [[] for _ in pictures]
    for (k, y, x), found in at.items():
        if (k, y, x) in clashes and same_pixel == "none":
            continue
        value, r, _ = found[-1 if same_pixel == "last" else 0]
        points[k].append((y, x, value, r))
    return _Points(z, pictures, (H, W), points)
