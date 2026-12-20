"""Single-page 8-bit RGB TIFFs at plain URLs that no index lists: an Excel workbook says how many there are.

The url is the workbook (.xlsx). One sheet of it has a header row and one row per group of files (a patient, a
slide, a well) below it; a column of that row (`params.count_column`) says how many files the group has. A file's
url is `params.template` with each `{header}` replaced by the row's cell in that column and `{i}` by the file's
number, counted up from `params.first` (0) without zero padding: image_0, image_1, ..., image_496. The planes are
the files of the first row in the order of their numbers, then those of the second row, and so on down the sheet.

Without `params.classes` the array is the pictures: zcyx uint8, one file per z plane, R, G, B as c. With it the
array is a label on the same planes, zyx uint8: plane k is filled with the id `classes` gives the value that
`params.class_column` holds in the row of plane k's file. No file is read for the label.

`open_array` reads the workbook only. A read fetches the files of the planes it is asked for and checks each
against `params.plane`; a file its host does not have is an error that names its url, never a plane of fill.
"""
import operator
import posixpath
import re
import zipfile
from collections import OrderedDict
from typing import BinaryIO, Callable
from xml.parsers import expat

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NUMBER = "i"                    # the placeholder of the template that is a file's number
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
URL_SAFE = re.compile(r"[A-Za-z0-9._~-]+")      # what a cell may hold to be written into a url as it is
LISTED = 12                     # sheets, columns, values or rows an error lists
PART_MAX = 64 << 20             # bytes of one part's XML, inflated: a table of file counts is some hundred kB
SHEET_ROWS = 1_048_576          # Excel's last row
WARM = 1 << 20                  # bytes from the start of each file under a box that are asked for in one call
KEPT = 8                        # decoded files kept: the harness asks for a plane once per channel

Attrs = dict[str, str]
Cell = float | str              # a number; any other filled cell as its text
Rows = list[tuple[int, dict[int, Cell]]]        # (the sheet's row number, {column from 1: its cell})


def _some(items: list[str], limit: int = LISTED) -> str:
    return ", ".join(items[:limit]) + (f", ... ({len(items)} in all)" if len(items) > limit else "")


def _text(cell: Cell) -> str:
    """A cell as the text a template, a class or an error shows: a whole number without its '.0'."""
    if isinstance(cell, float):
        return str(int(cell)) if cell.is_integer() else repr(cell)
    return cell.strip()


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
    if "_rels/.rels" not in book.namelist():
        raise ValueError(f"{url}: a zip, but not an Excel workbook (.xlsx): it has no _rels/.rels; its members "
                         f"are {[n[:60] for n in book.namelist()[:LISTED]]}")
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
        self.rows: Rows = []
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
                return value
            return number if np.isfinite(number) else value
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


class _Workbook:
    """The .xlsx at `url`, read by range (27 kB of it here), its sheets parsed when they are asked for."""

    def __init__(self, url: str, io: IO) -> None:
        self.url = url
        try:
            try:
                self._zip = zipfile.ZipFile(io.open(url))
            except NeedsFetch:                              # a server without Range, a deflated zip member
                self._zip = zipfile.ZipFile(io.fetch(url))
        except zipfile.BadZipFile as e:
            raise ValueError(f"{url}: not an Excel workbook (.xlsx, a zip of XML parts): {e}. The url of this "
                             "reader is the workbook that counts the files; an .xls or .csv is not read") from None
        self.sheets, strings = _sheets(self._zip, url)
        if not self.sheets:
            raise ValueError(f"{url}: the workbook has no worksheet")
        self._strings = _shared_strings(self._zip, strings, url) if strings else None

    def rows(self, name: str) -> Rows:
        part = dict(self.sheets)[name]
        found = _SheetRows(f"{self.url} sheet {name!r}", self._strings)
        with _part(self._zip, part, self.url) as fh:
            _parse(fh, f"{self.url}::{part}", found.start, found.end, found.text)
        return found.rows

    def offered(self) -> str:
        """The worksheets by name, each with its number of filled rows and how its first filled row starts."""
        lines = []
        for name, _ in self.sheets[:LISTED]:
            rows = self.rows(name)
            first = [_text(c)[:40] for _, c in sorted(rows[0][1].items())] if rows else []
            lines.append(f"{name!r} ({len(rows)} filled rows, the first: {_some([repr(c) for c in first], 6)})")
        return "; ".join(lines) + (f"; and {len(self.sheets) - LISTED} more" if len(self.sheets) > LISTED else "")


class _Table:
    """One sheet with a header row. The first filled row is the header: each of its cells names its column.
    Every later filled row is one group of files."""

    def __init__(self, what: str, rows: Rows) -> None:
        self.what = what
        if not rows:
            raise ValueError(f"{what}: the sheet has no filled cell")
        self.header_row, header = rows[0]
        self.names: dict[int, str] = {col: _text(cell) for col, cell in sorted(header.items())}
        self.rows = rows[1:]
        if not self.rows:
            raise ValueError(f"{what}: the sheet has a header row (row {self.header_row}) and no row below it")

    def column(self, name: object, param: str, use: str) -> int:
        """The column whose header is `name`, the value of params.<param>."""
        hits = [col for col, text in self.names.items() if text == name]
        if len(hits) == 1:
            return hits[0]
        if name is None:
            why = f"params.{param} is needed: the header of the column that {use}"
        elif not isinstance(name, str):
            why = f"params.{param} must be a column's header as text (quote one that YAML reads as a number), " \
                  f"got {name!r}"
        elif hits:
            why = f"params.{param}: {name!r} is the header of {len(hits)} columns " \
                  f"({', '.join(_letters(c) for c in hits)}), so it names none"
        else:
            why = f"params.{param}: {name!r} is not a header of the sheet (it is to name the column that {use})"
        raise ValueError(f"{self.what}: {why}. Row {self.header_row} is the header, and the {len(self.rows)} rows "
                         f"below it hold: {self.columns()}")

    def columns(self) -> str:
        """Every named column with what its cells hold, which shows which column counts files, which ones a url
        is written from and which one is a class."""
        lines = []
        for col, name in self.names.items():
            cells = [cells[col] for _, cells in self.rows if col in cells]
            numbers = [c for c in cells if isinstance(c, float)]
            texts = [_text(c) for c in cells if isinstance(c, str)]
            holds = []
            if numbers:
                whole = all(n.is_integer() for n in numbers)
                span = f"{_text(min(numbers))} to {_text(max(numbers))}"
                holds.append(f"{len(numbers)} whole numbers, {span}, their sum {int(sum(numbers))}" if whole
                             else f"{len(numbers)} numbers, {span}")
            if texts:
                counts: dict[str, int] = {}
                for t in texts:
                    counts[t] = counts.get(t, 0) + 1
                if len(counts) <= LISTED:
                    holds.append(f"{len(texts)} texts: " + ", ".join(f"{t[:40]!r} (x{n})" for t, n in counts.items()))
                else:
                    holds.append(f"{len(texts)} texts, {len(counts)} different, e.g. "
                                 + ", ".join(repr(t[:40]) for t in list(counts)[:3]))
            lines.append(f"{name[:60]!r} (column {_letters(col)}: {'; '.join(holds) or 'empty'})")
        return "; ".join(lines)

    def cells(self, col: int, param: str) -> list[Cell]:
        """The column's cell of every row; a row without one is refused."""
        empty = [row for row, cells in self.rows if col not in cells]
        if empty:
            raise ValueError(f"{self.what}: column {self.names[col]!r} (params.{param}) is empty in "
                             f"{len(empty)} of the {len(self.rows)} rows below the header: rows "
                             f"{_some([str(r) for r in empty])}. Every filled row of the sheet is a group of "
                             "files, and this reader leaves none out")
        return [cells[col] for _, cells in self.rows]


# ------------------------------------------------------------------------------------------------- the params

def _whole(value: object, what: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"{what} must be a whole number of at least {least}, got {value!r}")
    return value


def _fields(template: object, table: _Table) -> list[str]:
    """The headers the template names: an http(s) url with {i} for the file's number and the header of a column
    for every other placeholder."""
    example = "e.g. 'https://host/data/{bag_label}/{patient_id}/image_{i}.tif'"
    if not isinstance(template, str) or not template:
        raise ValueError(f"{table.what}: params.template is needed: the url of one file, with {{{NUMBER}}} where "
                         f"its number is written and {{header}} where a cell of its row is, {example}. Row "
                         f"{table.header_row} is the header, and the {len(table.rows)} rows below it hold: "
                         f"{table.columns()}")
    if not re.match(r"https?://[^/{}]+/", template) or "::" in template:
        raise ValueError(f"params.template {template!r} must be a plain http(s) url of one file with its host "
                         f"written out, {example}; no zip member")
    names = PLACEHOLDER.findall(template)
    if "{" in PLACEHOLDER.sub("", template) or "}" in PLACEHOLDER.sub("", template):
        raise ValueError(f"params.template {template!r} has a brace that is not part of a {{header}}")
    if NUMBER not in names:
        raise ValueError(f"params.template {template!r} has no {{{NUMBER}}}: that is where the number of a "
                         f"row's file is written, counted up from params.first, {example}")
    return [n for n in dict.fromkeys(names) if n != NUMBER]


def _classes(given: object) -> dict[str, int]:
    if not isinstance(given, dict) or not given:
        raise ValueError(f"params.classes must be a mapping of the class column's values to ids, e.g. "
                         f"{{control: 1, NPM1: 2}}, got {given!r}")
    out: dict[str, int] = {}
    for key, value in given.items():
        if isinstance(key, bool) or not isinstance(key, (str, int)):
            raise ValueError(f"params.classes: a key is a value of the class column as text or a whole number, "
                             f"got {key!r}")
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 255:
            raise ValueError(f"params.classes: the id of {key!r} must be a whole number from 1 to 255 (0 is 'no "
                             f"class' to the harness, and every plane here has a class), got {value!r}")
        out[str(key).strip()] = value
    return out


# -------------------------------------------------------------------------------------------------- the arrays

def _status(error: BaseException) -> int | None:
    """The HTTP status of an error that `io` passes on from a host, else None."""
    code = getattr(getattr(error, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _extent(sel: int | slice, n: int, axis: str) -> int | None:
    """How long a region is along an axis of n: None for an index, which drops the axis."""
    if isinstance(sel, slice):
        return len(range(n)[sel])
    k = operator.index(sel)
    if not -n <= k < n:
        raise IndexError(f"{axis} {k} is outside the array's {n}")
    return None


def _select(region: dict[str, int | slice], axes: str, shape: tuple[int, ...]) -> tuple[list[int | slice], list[int | None]]:
    """(the region along each axis, a missing one whole; its extent there, None for an index)."""
    extra = sorted(set(region) - set(axes))
    if extra:
        raise ValueError(f"region names {extra}; this array's axes are {axes!r}")
    sel = [region.get(a, slice(None)) for a in axes]
    return sel, [_extent(s, n, a) for s, n, a in zip(sel, shape, axes)]


class _Files:
    """The files in plane order, each a row of the sheet and a number: what the two arrays share."""

    def __init__(self, table: _Table, template: str, fields: dict[str, list[str]], counts: list[int],
                 first: int) -> None:
        self._table, self._template, self._fields, self._counts, self._first = table, template, fields, counts, first
        self.ends = np.cumsum(np.asarray(counts, dtype=np.int64))    # per row: the plane after its last
        self.planes = int(self.ends[-1])

    def place(self, k: int) -> tuple[int, int]:
        """(index of the row, number of the file) of plane k."""
        r = int(np.searchsorted(self.ends, k, side="right"))
        return r, self._first + k - (int(self.ends[r - 1]) if r else 0)

    def row_url(self, r: int) -> str:
        """The url of row r's files, {i} still in it."""
        def cell(m: re.Match[str]) -> str:
            return m.group(0) if m.group(1) == NUMBER else self._fields[m.group(1)][r]
        return PLACEHOLDER.sub(cell, self._template)

    def url(self, k: int) -> str:
        r, number = self.place(k)
        return self.row_url(r).replace(f"{{{NUMBER}}}", str(number))

    def where(self, k: int) -> str:
        r, number = self.place(k)
        last = self._first + self._counts[r] - 1
        return (f"plane {k}, file number {number} of row {self._table.rows[r][0]} of the sheet, which counts "
                f"{self._counts[r]} files there, numbers {self._first} to {last}")

    def doubled(self) -> tuple[int, int, str] | None:
        """Two rows of the sheet whose files have the same urls, with those urls, if there are such."""
        seen: dict[str, int] = {}
        for r, (row, _) in enumerate(self._table.rows):
            if self._counts[r] and (other := seen.setdefault(self.row_url(r), row)) != row:
                return other, row, self.row_url(r)
        return None


class _Pictures:
    """The files as zcyx uint8: a file per z plane, R, G, B as c."""

    def __init__(self, io: IO, files: _Files, plane: tuple[int, int]) -> None:
        self._io, self._files = io, files
        self.height, self.width = plane
        self.axes = "zcyx"
        self.shape: tuple[int, ...] = (files.planes, 3, self.height, self.width)
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None   # the table states none, and no file is read at open
        self.access: str = "plane"      # a file per plane: any box of it costs that file
        self._kept: OrderedDict[int, np.ndarray] = OrderedDict()

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (z, *inner), _ = _select(region, self.axes, self.shape)
        planes = range(self.shape[0])
        if not isinstance(z, slice):
            return self._decoded([planes[operator.index(z)]])[0][tuple(inner)].copy()
        if not planes[z]:
            return np.empty((0, *np.empty(self.shape[1:], bool)[tuple(inner)].shape), self.dtype)
        return np.stack([plane[tuple(inner)] for plane in self._decoded(list(planes[z]))])

    def _missing(self, k: int) -> FileNotFoundError:
        return FileNotFoundError(
            f"{self._files.url(k)}: its host says this file is not there (404). It is {self._files.where(k)}. "
            "The table counts a file that the host does not have under this number: the numbering has a gap, "
            "or does not start at params.first, or the table has changed. This reader never fills a missing "
            "plane: the files need another list than this table's counts")

    def _decoded(self, ks: list[int]) -> list[np.ndarray]:
        """Planes ks as (3, height, width) arrays. The files that are not held are asked for in one call."""
        need = [k for k in dict.fromkeys(ks) if k not in self._kept]
        many = getattr(self._io, "read_many", None)
        if many is not None and need:
            try:    # the first MiB of each, side by side: all of a small file, which `open` below then holds
                found = many([(self._files.url(k), 0, WARM) for k in need])
            except NeedsFetch:
                found = [b""] * len(need)       # a host without Range: each file is taken whole below
            for k, body in zip(need, found):
                if body is None:
                    raise self._missing(k)
        fresh = {k: self._decode(k) for k in need}
        out = [fresh[k] if k in fresh else self._kept[k] for k in ks]
        for k, plane in fresh.items():
            self._kept[k] = plane
            while len(self._kept) > KEPT:
                self._kept.popitem(last=False)
        return out

    def _open(self, k: int) -> BinaryIO:
        url = self._files.url(k)
        try:
            try:
                return self._io.open(url)
            except NeedsFetch:
                return open(self._io.fetch(url), "rb")
        except Exception as e:      # io passes on the host's answer; its class is not part of the snippet API
            if _status(e) in (404, 410):
                raise self._missing(k) from None
            raise

    def _decode(self, k: int) -> np.ndarray:
        url = self._files.url(k)
        with self._open(k) as fh:
            try:
                tif = tifffile.TiffFile(fh)
            except tifffile.TiffFileError as e:
                raise ValueError(f"{url}: not a TIFF ({e}); it is {self._files.where(k)}") from None
            with tif:
                return self._page(tif, url)

    def _page(self, tif: tifffile.TiffFile, url: str) -> np.ndarray:
        page = tif.pages[0]
        is_rgb = page.photometric == tifffile.PHOTOMETRIC.RGB and page.samplesperpixel == 3
        if len(tif.pages) != 1 or not is_rgb or page.dtype != np.uint8:
            raise ValueError(f"{url}: {_stated(tif)}; this reader takes single-page 8-bit RGB TIFFs (3 samples "
                             "a pixel, no alpha)")
        if (page.imagelength, page.imagewidth) != (self.height, self.width):
            raise ValueError(f"{url}: the picture is {page.imagelength} rows by {page.imagewidth} columns, and "
                             f"params.plane says [{self.height}, {self.width}]; every file of one array has "
                             "the same size, and this reader pads or scales none")
        data = np.asarray(page.asarray())
        if page.axes == "YXS":
            data = np.moveaxis(data, -1, 0)
        elif page.axes != "SYX":
            raise ValueError(f"{url}: an RGB page with axes {page.axes!r}; this reader knows YXS and SYX")
        return np.ascontiguousarray(data)

    def first_file(self) -> str:
        """What the first file says about itself, for the error of a missing params.plane."""
        with self._open(0) as fh, tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            return (f"the first file, {self._files.url(0)}, has {_stated(tif)}: plane [{page.imagelength}, "
                    f"{page.imagewidth}]")


def _stated(tif: tifffile.TiffFile) -> str:
    page = tif.pages[0]
    return (f"{len(tif.pages)} page(s), the first {page.imagelength} rows by {page.imagewidth} columns, "
            f"{page.dtype}, photometric {page.photometric.name}, {page.samplesperpixel} sample(s) a pixel")


class _RowClass:
    """The class of each file's row as zyx uint8: every pixel of plane k holds the id of its row's class."""

    def __init__(self, ids: list[int], files: _Files, plane: tuple[int, int]) -> None:
        self._ids, self._ends = np.asarray(ids, dtype=np.uint8), files.ends     # per row
        self.axes = "zyx"
        self.shape: tuple[int, ...] = (files.planes, *plane)
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = "chunk"      # a box costs nothing: no file is read for it

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (z, _, _), extents = _select(region, self.axes, self.shape)
        planes = range(self.shape[0])
        ks = np.asarray(planes[z] if isinstance(z, slice) else [planes[operator.index(z)]], dtype=np.int64)
        ids = self._ids[np.searchsorted(self._ends, ks, side="right")]
        out = np.empty([len(ks)] + [1 if e is None else e for e in extents[1:]], np.uint8)
        out[...] = ids.reshape(-1, 1, 1)
        return out.reshape([e for e in extents if e is not None])


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    if len(src.urls) != 1:
        raise ValueError(f"this snippet takes one url, the Excel workbook (.xlsx) that counts the files; the "
                         f"files themselves are named by params.template. Got {len(src.urls)} urls")
    url = src.urls[0]
    book = _Workbook(url, io)
    names = [name for name, _ in book.sheets]
    sheet = params.get("sheet")
    if sheet is None and len(names) == 1:
        sheet = names[0]
    if sheet not in names:
        why = "params.sheet is needed: the workbook has several worksheets" if sheet is None else \
            f"params.sheet {sheet!r} is not a worksheet of the workbook"
        raise ValueError(f"{url}: {why}. Give the name of the one with a header row and a row per group of "
                         f"files. The worksheets: {book.offered()}")
    table = _Table(f"{url} sheet {sheet!r}", book.rows(sheet))

    count_col = table.column(params.get("count_column"), "count_column", "says how many files a row has")
    template = params.get("template")
    fields = _fields(template, table)
    first = _whole(params.get("first", 0), "params.first (the number of a row's first file)", 0)

    counts: list[int] = []
    for (row, _), cell in zip(table.rows, table.cells(count_col, "count_column")):
        text = _text(cell)
        if not (text.isascii() and text.isdigit()):
            raise ValueError(f"{table.what}: row {row} has {text[:40]!r} in column {table.names[count_col]!r} "
                             "(params.count_column); the number of a row's files is a whole number, 0 or more. "
                             f"The columns: {table.columns()}")
        counts.append(int(text))
    total = sum(counts)
    stated = f"the sheet counts {total} files in {len(counts)} rows (column {table.names[count_col]!r})"
    if "count" not in params:
        raise ValueError(f"{table.what}: params.count is needed, the number of files in all, so that a table "
                         f"that has changed is noticed: {stated}")
    if _whole(params["count"], "params.count (the number of files in all)", 1) != total:
        raise ValueError(f"{table.what}: params.count is {params['count']}, and {stated}. The table is not the "
                         "one the binding was written for, or the count is another column's")

    values: dict[str, list[str]] = {}
    for name in fields:
        col = table.column(name, "template", f"{{{name}}} of the template is written from")
        values[name] = [_text(cell) for cell in table.cells(col, "template")]
        bad = [(row, v) for (row, _), v in zip(table.rows, values[name]) if not URL_SAFE.fullmatch(v)]
        if bad:
            raise ValueError(f"{table.what}: column {name!r} holds values that cannot be written into a url as "
                             f"they are (letters, digits and . _ ~ - only; this reader escapes nothing): "
                             f"{_some([f'{v[:40]!r} (row {row})' for row, v in bad])}")
    files = _Files(table, str(template), values, counts, first)
    if (twice := files.doubled()) is not None:
        raise ValueError(f"{table.what}: rows {twice[0]} and {twice[1]} give their files the same urls "
                         f"({twice[2]}); a file is one plane. The template leaves out the column that tells "
                         "the rows apart")

    ids: list[int] | None = None
    if "classes" in params or "class_column" in params:
        class_col = table.column(params.get("class_column"), "class_column", "holds the class of a row's files")
        texts = [_text(cell) for cell in table.cells(class_col, "class_column")]
        tally: dict[str, list[int]] = {}
        for text, n in zip(texts, counts):
            rows_files = tally.setdefault(text, [0, 0])
            rows_files[0], rows_files[1] = rows_files[0] + 1, rows_files[1] + n
        offered = _some([f"{t[:40]!r} ({r} rows, {n} files)" for t, (r, n) in tally.items()], 40)
        if "classes" not in params:
            raise ValueError(f"{table.what}: params.classes is needed with params.class_column: a mapping of "
                             f"the values of column {table.names[class_col]!r} to ids from 1 to 255. Its "
                             f"values: {offered}")
        classes = _classes(params["classes"])
        lacking = [t for t in tally if t not in classes]
        if lacking:
            raise ValueError(f"{table.what}: params.classes has no id for {_some([repr(t[:40]) for t in lacking])} "
                             f"of column {table.names[class_col]!r}; every row's value needs one (a plane "
                             f"without a class is not written). The column's values: {offered}")
        ids = [classes[t] for t in texts]

    plane = params.get("plane")
    if plane is None:
        raise ValueError(f"params.plane is needed: [height, width] of every file, which each read checks on the "
                         f"file it fetches (the array is opened without reading one). Here "
                         f"{_Pictures(io, files, (0, 0)).first_file()}")
    if not (isinstance(plane, (list, tuple)) and len(plane) == 2
            and all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in plane)):
        raise ValueError(f"params.plane must be [height, width] of every file, two whole numbers above 0, got "
                         f"{plane!r}")
    size = (int(plane[0]), int(plane[1]))
    return _Pictures(io, files, size) if ids is None else _RowClass(ids, files, size)
