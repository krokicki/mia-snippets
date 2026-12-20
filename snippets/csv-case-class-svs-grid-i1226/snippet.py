"""The class a CSV table gives one whole-slide image, as a yx uint8 label on the full-resolution pixel grid of
that slide: every pixel holds the id of the slide's class.

Such a dataset is a set of slides, each a tiled TIFF of its own height and width (Aperio SVS; Zenodo 12809470:
`Case01.svs` ... `Case30.svs`), and one table for all of them with a row per case: a column with the case's number
and a column with its class (`CHALLENGING_GT_RES.csv`: `CASE_NR,TYPE`, then `1,LUSC`, `2,LUAD`, ...). The slides'
pixels are read by wsi-tiff-tiles-i200, one array per slide. This snippet presents the annotation the same way,
one array per slide, so that each pairs with its slide:

- the urls are the table and the slide, in any order;
- the slide is asked for the height and width of its first IFD, the level wsi-tiff-tiles-i200 reads, and for its
  pixel size; no pixel is decoded;
- the slide's row is the one whose `case_column` is the number in the slide's file name (`Case01.svs` is case 1),
  or `case` where the name does not say it;
- the label is the 1-based position of that row's `class_column` in `classes`, on every pixel.

`open_array` reads the table whole (32 kB here) and the slide's first IFD (3 MiB of Case21.svs in io's 1 MiB
blocks, the ones wsi-tiff-tiles-i200 fetches when it opens the slide); `read` touches no file.
"""
import csv
import re
import struct
from collections import Counter
from io import StringIO
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "csv-case-class-svs-grid-i1226"
URLS = (f"{NAME} takes two urls, in any order: the CSV table with a row per case, and the one slide (a TIFF, e.g. "
        "an Aperio SVS) this array is the label of")
LISTED = 40                     # columns, values or lines named in an error
VALUES_SHOWN = 12               # distinct values of one column shown where the columns are listed
MAX_TABLE = 16 << 20            # bytes; a longer file is not a table with a row per slide
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")       # classic and BigTIFF, either byte order
BINARY_MAGIC = (b"\x89HDF", b"PK\x03\x04", b"MATLAB ", b"\x89PNG", b"\x1f\x8b", b"\xff\xd8\xff")
DELIMITERS = ",;\t|"
WHOLE = re.compile(r"[+-]?\d+(\.0*)?")
ESCAPE = re.compile(rb"%([0-9A-Fa-f]{2})")
MPP = re.compile(r"\|\s*MPP\s*=\s*([0-9.eE+-]+)")           # Aperio ImageDescription: microns per pixel
Value = int | str               # what a cell holds: a whole number, or its text
Region = dict[str, int | slice]


class _SlideClass:
    """The label: yx, the slide's grid, every pixel the id of the slide's class."""

    def __init__(self, label: int, height: int, width: int, voxel_size_nm: dict[str, float] | None,
                 classes: list[Value], case: int) -> None:
        self._label = label
        self.axes: str = "yx"
        self.shape: tuple[int, ...] = (height, width)
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm
        self.access: str = "chunk"                  # a box costs nothing: no file is read for it
        self.classes, self.case = classes, case     # for a test or a debugging round: ids in order, the row's case

    def read(self, region: Region) -> np.ndarray:
        sides: list[int] = []                       # the lengths of y and x that the block keeps
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                       # IndexError, as numpy raises it; an index drops its axis
        return np.full(sides, self._label, dtype=self.dtype)


# ---- the table ------------------------------------------------------------------------------------------------

def _value(text: str) -> Value:
    """A cell, or an entry of params.classes, as it is compared: a whole number as that number ('1', '01' and
    '1.0' are 1), anything else as its text without the white space around it."""
    text = text.strip()
    return int(text.split(".")[0]) if WHOLE.fullmatch(text) else text


def _order(v: Value) -> tuple[bool, Value]:
    """Numbers by size, then words by spelling."""
    return (isinstance(v, str), v)


def _holds(counts: Counter) -> str:
    """The distinct values of a column, each with its number of rows, as an error names them."""
    rows = [f"{v!r} (x{counts[v]})" for v in sorted(counts, key=_order)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    plural = "s" if len(rows) != 1 else ""
    return f"{len(rows)} distinct value{plural}, each with its rows: {', '.join(rows[:LISTED]) or 'none'}{more}"


class _Table:
    """A delimited text table whose first row names the columns. Columns without a header and rows without a
    value are not part of it: a spreadsheet exports them as runs of delimiters."""

    def __init__(self, data: bytes, url: str) -> None:
        self.url = url
        if data.startswith(BINARY_MAGIC + TIFF_MAGIC) or b"\0" in data[:4096]:
            raise ValueError(f"{url} is not a text table (its first bytes are {data[:8]!r}). {URLS}")
        try:
            text = data.decode("utf-8-sig")         # a byte order mark is not part of the first header
        except UnicodeDecodeError:
            text = data.decode("latin-1")
        first = next((line for line in text.splitlines() if line.strip()), "")
        delimiter = max(DELIMITERS, key=first.count)
        header: list[str] | None = None
        self.rows: list[list[str]] = []
        self.lines: list[int] = []                  # the line each row ends on, from 1
        reader = csv.reader(StringIO(text, newline=""), delimiter=delimiter)
        for row in reader:
            if not any(cell.strip() for cell in row):       # an empty line, or one of delimiters only
                continue
            if header is None:
                header = [cell.strip() for cell in row]
            else:
                self.rows.append(row)
                self.lines.append(reader.line_num)
        if header is None:
            raise ValueError(f"the table {url} is empty. {URLS}")
        self.header = header
        self.named = [i for i, name in enumerate(header) if name]

    def cells(self, at: int) -> list[str]:
        """The cells of column `at`, one per row; a row that ends before it has an empty one."""
        return [row[at].strip() if len(row) > at else "" for row in self.rows]

    def columns(self) -> str:
        """The table's columns as an error names them: each with the values it holds and their rows where they
        are few, which is what tells a class column from a case number."""
        shown: list[str] = []
        for i in self.named[:LISTED]:
            counts = Counter(_value(cell) for cell in self.cells(i))
            values = sorted(counts, key=_order)
            if len(values) <= VALUES_SHOWN:
                shown.append(f"{self.header[i]!r}: " + (", ".join(f"{v!r} (x{counts[v]})" for v in values)
                                                        or "no rows"))
            else:
                shown.append(f"{self.header[i]!r}: {len(values)} distinct values, {values[0]!r} to {values[-1]!r}")
        more = f"; and {len(self.named) - LISTED} more columns" if len(self.named) > LISTED else ""
        unnamed = len(self.header) - len(self.named)
        blank = f" ({unnamed} further columns have no header and are not read)" if unnamed else ""
        return (f"the table {self.url} has {len(self.rows)} data rows and the columns (each with its values and "
                f"their rows): {'; '.join(shown) or 'none with a header'}{more}{blank}")

    def column(self, param: str, name: object, what: str) -> int:
        """The position of the column whose header is `name`, the value of params.<param>."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"params.{param} is needed, the header of the column that holds {what} (got "
                             f"{name!r}); {self.columns()}")
        at = [i for i in self.named if self.header[i] == name.strip()]
        if len(at) != 1:
            raise ValueError(f"params.{param} {name!r} is the header of {len(at)} columns; it must be the header, "
                             f"spelled as the table spells it, of the one column that holds {what}; "
                             f"{self.columns()}")
        return at[0]


def _whole(io: IO, url: str) -> bytes:
    """The whole table: read by range, or staged where ranges will not do (a deflated zip member). A file longer
    than MAX_TABLE is refused before it is read."""
    def check(size: int) -> None:
        if size > MAX_TABLE:
            raise ValueError(f"{url} is {size} bytes, more than the {MAX_TABLE} this snippet reads whole for a "
                             f"table with a row per case. {URLS}")
    try:
        fh: BinaryIO = io.open(url)
    except NeedsFetch:
        path: Path = io.fetch(url)
        check(path.stat().st_size)
        return path.read_bytes()
    with fh:
        check(fh.seek(0, 2))
        fh.seek(0)
        return fh.read()


def _classes(classes: object, column: str, holds: str) -> list[Value]:
    """params.classes as the values it names, in id order. Refused: anything but a list of 1 to 255 different
    words and whole numbers."""
    named: list[Value] = []
    for entry in classes if isinstance(classes, (list, tuple)) else []:
        if isinstance(entry, float) and entry.is_integer():     # 3.0, as a binding that went through JSON writes it
            entry = int(entry)
        if isinstance(entry, bool) or not isinstance(entry, (int, str)) or not str(entry).strip():
            named = []
            break
        named.append(_value(entry) if isinstance(entry, str) else entry)
    if not named or len(named) > 255 or len(set(named)) != len(named):
        raise ValueError(f"params.classes is needed: the values of column {column!r} in class id order, 1 to 255 "
                         f"of them, each once, as the table writes them (words or whole numbers; got "
                         f"{str(classes)[:200]!r}). The id of a class is its position in the list, from 1, because "
                         f"0 is 'no class' to the harness. Column {column!r} holds {holds}. Give every slide of "
                         "one dataset the same list, so that an id is the same class on all of them, and say in "
                         "the binding's reasons what each value means and where that is written")
    return named


# ---- the slide ------------------------------------------------------------------------------------------------

def _file_name(url: str) -> str:
    """The name of the file a url stands for: the last part of a zip member's path, or of the url's path without
    its query and fragment; where that path ends `files/<name>/content` (Zenodo's API), `<name>`."""
    if "::" in url:
        parts = [p for p in url.split("::")[-1].split("/") if p]
    else:
        parts = [p for p in url.split("#", 1)[0].split("?", 1)[0].split("/") if p]
        if len(parts) >= 3 and parts[-1] == "content" and parts[-3] == "files":
            parts.pop()
    name = parts[-1] if parts else ""
    return ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), name.encode()).decode("utf-8", "replace")


def _case(case: object, slide_url: str, column: str, numbers: Counter) -> int:
    """The case number of the slide: params.case, or the one number in the slide's file name."""
    has = (f"Column {column!r} holds the case numbers {_ranges(sorted(numbers))}" if numbers
           else f"Column {column!r} holds no whole number")
    if case is not None:
        if isinstance(case, float) and case.is_integer():
            case = int(case)
        if isinstance(case, str) and WHOLE.fullmatch(case.strip()):
            case = _value(case)
        if isinstance(case, bool) or not isinstance(case, int):
            raise ValueError(f"params.case must be a whole number, the slide's value of column {column!r}; got "
                             f"{case!r}. {has}")
        return case
    name = _file_name(slide_url)
    stem = name.rsplit(".", 1)[0] if "." in name else name
    found = re.findall(r"\d+", stem)
    if len(found) != 1:
        raise ValueError(f"the slide's file name {name!r} (of {slide_url}) holds {len(found)} numbers "
                         f"{found[:LISTED]} before its extension, so it does not say which case it is: set "
                         f"params.case to the slide's value of column {column!r} and say in the binding's reasons "
                         f"where that is written. {has}")
    return int(found[0])


def _ranges(numbers: list[int]) -> str:
    """Sorted whole numbers as an error names them, runs joined: 1-30, 41, 43-44."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n <= runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}-{b}" for a, b in runs]
    more = f" and {len(shown) - LISTED} more runs" if len(shown) > LISTED else ""
    return ", ".join(shown[:LISTED]) + more


def _grid(fh: BinaryIO, url: str) -> tuple[int, int, dict[str, float] | None]:
    """(rows, columns, pixel size) of a slide's full-resolution level: the first IFD of its TIFF, which is the
    page wsi-tiff-tiles-i200 reads. Only that IFD's tags are read."""
    try:
        with tifffile.TiffFile(fh) as tif:
            page = tif.pages[0]
            if not isinstance(page, tifffile.TiffPage):
                raise ValueError(f"{url}: the first IFD is not an image page")
            height, width = int(page.imagelength), int(page.imagewidth)
            description = page.description or ""
    except (tifffile.TiffFileError, struct.error) as e:     # struct: a file that ends inside its header or IFD
        raise ValueError(f"{url}: not a TIFF file that tifffile can open ({e}). {URLS}") from None
    if height < 1 or width < 1:
        raise ValueError(f"{url}: the first IFD states {height} rows and {width} columns")
    voxel: dict[str, float] | None = None
    m = MPP.search(description)                     # as wsi-tiff-tiles-i200 states it, so label and raw agree
    if m:
        try:
            mpp = float(m.group(1))
        except ValueError:
            mpp = 0.0
        voxel = {"y": mpp * 1e3, "x": mpp * 1e3} if 0 < mpp < float("inf") else None
    return height, width, voxel


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: the file is staged whole
        return io.fetch(url).open("rb")


def _split(urls: list[str], io: IO) -> tuple[str, str]:
    """(the table's url, the slide's url): the slide is the one that starts as a TIFF does."""
    if len(urls) != 2:
        raise ValueError(f"{URLS}; got {len(urls)}: {urls[:LISTED]}")
    tiff: list[bool] = []
    for url in urls:
        with _open(io, url) as fh:
            tiff.append(fh.read(4) in TIFF_MAGIC)
    if tiff[0] == tiff[1]:
        raise ValueError(f"{URLS}; got {'two TIFF files' if tiff[0] else 'no TIFF file'}: {urls}. One array is "
                         "the label of one slide: bind a label per slide, each with the table and its slide")
    return (urls[1], urls[0]) if tiff[0] else (urls[0], urls[1])


def open_array(src: Source, io: IO) -> Array:
    table_url, slide_url = _split([u for url in src.urls for u in io.expand(url)], io)
    table = _Table(_whole(io, table_url), table_url)
    case_at = table.column("case_column", src.params.get("case_column"),
                           "each row's case number, the number in its slide's file name")
    class_at = table.column("class_column", src.params.get("class_column"), "each row's class")
    if case_at == class_at:
        raise ValueError(f"params.case_column and params.class_column both name {table.header[case_at]!r}: the "
                         f"case number and the class are two columns; {table.columns()}")
    case_name, class_name = table.header[case_at], table.header[class_at]
    cases = [_value(cell) for cell in table.cells(case_at)]
    values = [_value(cell) for cell in table.cells(class_at)]
    holds = _holds(Counter(values))
    # said after the table was read, so that the error lists the values to choose from
    named = _classes(src.params.get("classes"), class_name, holds)
    case = _case(src.params.get("case"), slide_url, case_name, Counter(c for c in cases if isinstance(c, int)))
    mine = [k for k, c in enumerate(cases) if c == case]
    if not mine:
        numbers = sorted({c for c in cases if isinstance(c, int)})
        words = Counter(c for c in cases if not isinstance(c, int))
        other = f"; and, not whole numbers, {_holds(words)}" if words else ""
        said = "params.case" if src.params.get("case") is not None else "the number in its file name"
        raise ValueError(f"no row of the table {table_url} has {case_name!r} = {case}, the case of the slide "
                         f"{slide_url} (from {said}). Column {case_name!r} holds the case numbers "
                         f"{_ranges(numbers) or 'none'}{other}. A slide without a row has no class: leave its "
                         "label out of the binding")
    found = sorted({values[k] for k in mine}, key=_order)
    if len(found) != 1:
        raise ValueError(f"the table {table_url} has {len(mine)} rows with {case_name!r} = {case}, on lines "
                         f"{[table.lines[k] for k in mine][:LISTED]}, and they give {class_name!r} as {found}: the "
                         "snippet does not choose between them")
    if found[0] not in named:
        raise ValueError(f"params.classes {named} does not name {found[0]!r}, the value of column {class_name!r} "
                         f"in the row with {case_name!r} = {case} (line {table.lines[mine[0]]}), the case of the "
                         f"slide {slide_url}. Column {class_name!r} holds {holds}. A value that is no class ('' is "
                         "an empty cell) leaves its slide without a label: leave that label out of the binding")
    with _open(io, slide_url) as fh:
        height, width, voxel = _grid(fh, slide_url)
    return _SlideClass(named.index(found[0]) + 1, height, width, voxel, named, case)
