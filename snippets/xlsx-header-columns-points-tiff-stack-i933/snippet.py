"""A grey TIFF z-stack (one page per z plane), or the points an Excel workbook (.xlsx) with a header row lists
for it, as a label on the stack's grid.

Written for Zenodo 20391579 (Kraemer et al., SLICE-2, Tribolium castaneum nuclei): in each
`Kraemer2026A-DS####-Segmentation.zip`, `...DS####TP####DR(D1)CH0001PL(YD).TIF`, 1000 deflate-compressed uint16
pages of 600 x 600 in strips of 16 rows with no calibration, and `...DS####TP####-NucleiCoordinates.xlsx`, one
sheet `Objects` whose row 1 names the columns `Nucleus`, `X`, `Y`, `Z` (shared strings) and whose every other row
is one nucleus: its name (`Nucleus_0001`, a shared string) and its centre in voxels of the stack.

Stack form (`urls: [<the TIFF>]`, no params): the pages as `zyx`, values and dtype as stored; the deposit's
time-merged `...CH(TM)PL(YD).TIF`, whose pages are RGB, as `czyx` with its three samples as c. Only the strips
that hold the rows of a region are decoded.

Label form (`urls: [<the workbook>, <the TIFF>]`, in either order, told apart by their first bytes): an integer
`zyx` array of the stack's shape, read from the TIFF's header. 0 where there is no point; the voxel of a point
holds its id. The binding names the header of the column that runs along each axis of the stack (`x_column`
along a page's width, `y_column` down its height, `z_column` through the pages) and the unit of the three
(`unit`: `voxel` or `um`); a param that is missing or does not fit raises with the sheet's header names, what
each column holds and the stack's size.

The workbook is a zip of XML parts; it is read with `zipfile` and `expat`, the sheet as a stream. `open_array`
reads the TIFF's header and, for a label, the shared strings and the whole sheet, and checks every row against
the grid.
"""
import math
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass
from typing import BinaryIO, Callable
from xml.parsers import expat

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")   # TIFF and BigTIFF, either byte order
ZIP_MAGIC = b"PK\x03\x04"
STACK_AXES = ("YX", "ZYX", "IYX", "QYX")    # tifffile's axes of a grey page or of a stack of them
NM = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "\\u00B5m": 1e3,     # micro sign, Greek mu,
      "micron": 1e3, "micrometer": 1e3, "mm": 1e6}                                          # ImageJ's escaped form
LABEL_PARAMS = ("x_column", "y_column", "z_column", "unit", "voxel_size_nm", "id_column", "sheet")
UNITS = ("voxel", "um")
WORKBOOK_MAX = 64 << 20     # bytes of the .xlsx: a points table is some hundred kB
PART_MAX = 256 << 20        # bytes of one part's XML, inflated
SHEET_ROWS = 1_048_576      # Excel's last row
ID_MAX = int(np.iinfo(np.uint32).max)
TEXT_CELLS = ("s", "str", "inlineStr")      # shared string, a formula's string, a string in the cell itself

Region = dict[str, int | slice]
Attrs = dict[str, str]
Cell = float | str | None       # a number; any other filled cell as its text; an empty cell


def _file(io: IO, url: str) -> tuple[BinaryIO, bool]:
    """(the file, whether it had to be staged whole)."""
    try:
        return io.open(url), False
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb"), True


def _magic(io: IO, url: str) -> bytes:
    fh, _ = _file(io, url)
    with fh:
        return fh.read(4)


def _picked(sel: int | slice, n: int) -> range:
    """The indices of an axis of length n that an int or a slice selects, as numpy would."""
    if isinstance(sel, slice):
        return range(n)[sel]
    k = range(n)[sel]           # IndexError when out of range, like numpy
    return range(k, k + 1)


def _selected(region: Region, shape: tuple[int, ...], axes: str = "zyx") -> tuple[list[int | slice], list[range]]:
    sel = [region.get(a, slice(None)) for a in axes]
    return sel, [_picked(s, n) for s, n in zip(sel, shape)]


# ---------------------------------------------------------------------------------------------------- the TIFF

@dataclass(frozen=True)
class _Header:
    shape: tuple[int, int, int]             # pages, rows, columns
    samples: int                            # samples a pixel: 1 for a grey stack, 3 for RGB pages
    dtype: np.dtype                         # in the machine's byte order
    access: str                             # what a region of a page costs
    voxel_size_nm: dict[str, float] | None  # the file's ImageJ calibration, the axes it gives; else None


def _strips(page: tifffile.TiffPage | tifffile.TiffFrame, ny: int) -> int:
    """Rows per strip of a page stored in strips that can be decoded one at a time, 0 for any other page (tiles,
    or samples stored as separate planes)."""
    key = page.keyframe
    rows = int(key.rowsperstrip or 0)
    if key.is_tiled or rows < 1 or (key.samplesperpixel != 1 and key.planarconfig != 1):
        return 0
    rows = min(rows, ny)
    counts = len(page.dataoffsets), len(page.databytecounts)
    return rows if counts == (-(-ny // rows),) * 2 else 0


def _calibration(tif: tifffile.TiffFile, planes: int) -> dict[str, float] | None:
    """ImageJ's calibration in nm: y and x from the Y/XResolution tags (pixels per unit), z from `spacing`.
    None for a file without ImageJ metadata in a unit of length: a plain TIFF's resolution tags are a print size."""
    meta = tif.imagej_metadata if tif.is_imagej else None
    if not meta or meta.get("unit") not in NM:
        return None
    scale, tags, out = NM[meta["unit"]], tif.pages[0].tags, {}
    for a, name in (("y", "YResolution"), ("x", "XResolution")):
        num, den = tags[name].value if name in tags else (0, 0)
        if num and den:
            out[a] = den / num * scale
    spacing = meta.get("spacing")
    if planes > 1 and isinstance(spacing, (int, float)) and spacing > 0:
        out["z"] = float(spacing) * scale
    return out or None


def _header(io: IO, url: str) -> _Header:
    """What the TIFF's tags say about the stack; no pixel is read."""
    fh, fetched = _file(io, url)
    with fh, tifffile.TiffFile(fh) as tif:
        series, pages = tif.series, tif.pages
        s = series[0] if series else None
        axes = s.axes if s is not None else ""
        sizes = dict(zip(axes, (int(n) for n in s.shape))) if s is not None else {}
        planes = sizes[axes[0]] if axes[:1] in ("Z", "I", "Q") else 1
        if (s is None or len(series) != 1 or axes.replace("S", "", 1) not in STACK_AXES or len(pages) != planes
                or (planes == 1 and axes[:1] != "Y" and axes[:2] != "SY")):
            first = f"the first with axes {axes!r} {tuple(s.shape)}" if s is not None else "none to read"
            raise ValueError(f"{url}: the TIFF has {len(pages)} page(s) in {len(series)} series, {first}; this "
                             "snippet reads one stack with one page per z plane, grey (tifffile axes YX, ZYX, IYX "
                             "or QYX) or of several samples a pixel such as RGB (the same with S), not channels "
                             "or time points as pages, nor a stack with one IFD for all planes")
        ny, nx = sizes["Y"], sizes["X"]
        # a file staged whole costs its bytes once; of one read by range, a region costs its strips or its page
        access = "file" if fetched else "chunk" if 0 < _strips(pages[0], ny) < ny else "plane"
        return _Header((planes, ny, nx), sizes.get("S", 1), np.dtype(s.dtype).newbyteorder("="), access,
                       _calibration(tif, planes))


class _Stack:
    """The stack form: the pages of one TIFF as zyx, or as czyx when a pixel has several samples (RGB), values
    and dtype as stored."""

    def __init__(self, io: IO, url: str, header: _Header) -> None:
        self._io, self._url, self._samples = io, url, header.samples
        self._last: tuple[int, np.ndarray] | None = None    # the last page decoded whole (pages not in strips)
        self.axes = "zyx" if header.samples == 1 else "czyx"
        self.shape: tuple[int, ...] = header.shape if header.samples == 1 else (header.samples, *header.shape)
        self.dtype = header.dtype
        self.voxel_size_nm = header.voxel_size_nm
        self.access = header.access

    def read(self, region: Region) -> np.ndarray:
        sel, picked = _selected(region, self.shape, self.axes)      # an int out of range raises IndexError
        out = np.zeros(tuple(len(p) for p in picked), self.dtype)
        if out.size:
            planes, rows, cols = picked[-3:]
            chans = picked[0] if self._samples > 1 else range(1)
            lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
            take = np.ix_(np.arange(rows.start, rows.stop, rows.step) - lo,
                          np.arange(cols.start, cols.stop, cols.step),
                          np.arange(chans.start, chans.stop, chans.step))
            fh, _ = _file(self._io, self._url)
            with fh, tifffile.TiffFile(fh) as tif:
                for i, k in enumerate(planes):
                    block = self._rows(tif, k, lo, hi)[take]        # rows, columns, samples
                    if self._samples > 1:
                        out[:, i] = np.moveaxis(block, -1, 0)
                    else:
                        out[i] = block[..., 0]
        # an axis indexed with an int is dropped, as numpy indexing does
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]

    def _rows(self, tif: tifffile.TiffFile, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi-1 of page k as (rows, columns, samples): only the strips that hold them are read and
        decoded."""
        ny, nx = self.shape[-2:]
        page = tif.pages[k]
        per = _strips(page, ny)
        if not per:                                         # tiles, or strips that are not rows of the page
            if self._last is None or self._last[0] != k:
                self._last = (k, self._whole(np.asarray(page.asarray()), page.keyframe.planarconfig != 1, k))
            return self._last[1][lo:hi]
        first, last = lo // per, (hi - 1) // per
        parts: list[np.ndarray] = []
        for s in range(first, last + 1):
            want = min(per, ny - s * per)
            offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
            tif.filehandle.seek(offset)
            data = tif.filehandle.read(count)
            if len(data) != count:
                raise ValueError(f"{self._url}: the file ends inside strip {s} of page {k}")
            decoded = page.keyframe.decode(data, s)[0]
            if decoded is None:                             # a strip without bytes is a strip of zeros
                parts.append(np.zeros((want, nx, self._samples), self.dtype))
                continue
            strip = np.asarray(decoded)
            if strip.size != want * nx * self._samples:
                raise ValueError(f"{self._url}: strip {s} of page {k} decodes to {strip.shape}, not {want} rows "
                                 f"of {nx} with {self._samples} sample(s)")
            parts.append(strip.reshape(want, nx, self._samples))
        return np.concatenate(parts)[lo - first * per:hi - first * per]

    def _whole(self, a: np.ndarray, separate: bool, k: int) -> np.ndarray:
        """A page decoded at once, as (rows, columns, samples)."""
        ny, nx = self.shape[-2:]
        if self._samples > 1 and separate and a.shape == (self._samples, ny, nx):
            a = np.moveaxis(a, 0, -1)                       # samples stored as planes of their own
        if a.size != ny * nx * self._samples or a.shape[:2] != (ny, nx):
            raise ValueError(f"{self._url}: page {k} is {a.shape}, not the stack's {ny} x {nx} with "
                             f"{self._samples} sample(s)")
        return a.reshape(ny, nx, self._samples).astype(self.dtype, copy=False)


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


def _member(book: zipfile.ZipFile, name: str, url: str) -> BinaryIO:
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
    with _member(book, rels, url) as fh:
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

    with _member(book, main[0], url) as fh:
        _parse(fh, f"{url}::{main[0]}", start)
    rels = _relations(book, main[0], url)
    strings = [path for kind, path in rels.values() if kind.endswith("/sharedStrings")]
    sheets = [(name, rels[rid][1]) for name, rid in tabs if rid in rels and rels[rid][0].endswith("/worksheet")]
    return sheets, strings[0] if strings else None


def _shared_strings(book: zipfile.ZipFile, part: str, url: str) -> list[str]:
    """The workbook's shared strings in the order cells count them, from 0. A string in several runs of rich
    text is their texts joined; its phonetic reading (rPh) is not part of it."""
    found: list[str] = []
    state: dict[str, int] = {"phonetic": 0, "in_t": 0}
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

    with _member(book, part, url) as fh:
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
    """Handlers that collect a worksheet with a header row. The first filled row is the header: every filled
    cell of it is text, the name of its column. Each later filled row is kept as one value per named column: a
    number as a float, any other filled cell as its text, an empty cell as None. A row without any filled cell
    is passed over, and so is a cell in a column the header does not name."""

    def __init__(self, what: str, strings: list[str] | None) -> None:
        self.what, self._strings = what, strings
        self.header_row = 0
        self.columns: list[tuple[int, str]] = []            # (column from 1, its name), left to right
        self.rows: list[tuple[int, tuple[Cell, ...]]] = []  # (row number, a value per named column)
        self._in_data = False
        self._row, self._col = 0, 0
        self._cells: dict[int, tuple[str, str]] = {}        # column -> (cell type, text of its value)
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
            if "".join(self._parts).strip():
                self._cells[self._col] = (self._type, "".join(self._parts))
        elif name == "row" and self._cells:
            self._close_row()

    def _text(self, col: int, kind: str, value: str) -> str:
        """The text of a cell that is not a number."""
        if kind != "s":
            return value
        try:
            if self._strings is None:
                raise IndexError
            return self._strings[range(len(self._strings))[int(value)]]
        except (ValueError, IndexError):
            have = "no shared strings" if self._strings is None else f"{len(self._strings)} shared strings"
            raise ValueError(f"{self.what}: cell {_letters(col)}{self._row} is shared string number "
                             f"{value[:20]!r}, and the workbook has {have}") from None

    def _close_row(self) -> None:
        if not self.columns:
            cells = sorted(self._cells.items())
            names = [self._text(col, kind, value).strip() if kind in TEXT_CELLS else "" for col, (kind, value) in cells]
            if not all(names) or len(set(names)) != len(names):
                kinds = {"n": "number", "s": "text", "str": "text", "inlineStr": "text", "b": "boolean",
                         "e": "error", "d": "date"}
                shown = ", ".join(f"{_letters(col)}{self._row} = {(name or value)[:30]!r} ({kinds.get(kind, kind)})"
                                  for (col, (kind, value)), name in list(zip(cells, names))[:8])
                raise ValueError(f"{self.what}: its first filled row, row {self._row}, is not a header: {shown}. "
                                 "This snippet reads a sheet whose first filled row names its columns, each "
                                 "filled cell of it a text of its own, and whose every later filled row is one point")
            self.header_row, self.columns = self._row, [(col, name) for (col, _), name in zip(cells, names)]
            return
        values: list[Cell] = []
        for col, _ in self.columns:
            kind, value = self._cells.get(col, ("", ""))
            if not kind:
                values.append(None)
                continue
            number = math.nan
            if kind == "n":
                try:
                    number = float(value)
                except ValueError:
                    pass
            values.append(number if math.isfinite(number) else self._text(col, kind, value))
        if any(v is not None for v in values):
            self.rows.append((self._row, tuple(values)))


@dataclass(frozen=True)
class _Table:
    url: str
    sheet: str
    header_row: int
    columns: tuple[tuple[int, str], ...]            # (column from 1, its header's name)
    rows: tuple[int, ...]                           # the sheet's number of each filled row below the header
    values: tuple[tuple[Cell, ...], ...]            # per row, a value per column

    def names(self) -> list[str]:
        return [name for _, name in self.columns]

    def column(self, name: str) -> list[Cell]:
        k = self.names().index(name)
        return [row[k] for row in self.values]


def _table(io: IO, url: str, sheet: object) -> _Table:
    fh, _ = _file(io, url)
    with fh:
        if fh.seek(0, 2) > WORKBOOK_MAX:
            raise ValueError(f"{url}: {fh.tell()} bytes, more than {WORKBOOK_MAX}: not a points table")
        fh.seek(0)
        try:
            book = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{url}: not a zip ({e}); an .xlsx workbook is one") from None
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
                with _member(book, part, url) as part_fh:
                    _parse(part_fh, f"{url}::{part}", rows.start, rows.end, rows.text)
            except (zipfile.BadZipFile, zlib.error, EOFError) as e:     # a part whose CRC or deflate stream is wrong
                raise ValueError(f"{url}: a damaged workbook: {e}") from None
    if not rows.columns:
        raise ValueError(f"{url}: sheet {name!r} has no filled row: no header and no points")
    if not rows.rows:
        raise ValueError(f"{url}: sheet {name!r} has the header {[n[:40] for _, n in rows.columns[:40]]} in row "
                         f"{rows.header_row} and no filled row below it: no points")
    return _Table(url, name, rows.header_row, tuple(rows.columns), tuple(r for r, _ in rows.rows),
                  tuple(v for _, v in rows.rows))


# ---------------------------------------------------------------------------------------------------- the label

def _positive(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _offered(table: _Table, tiff_url: str, header: _Header) -> str:
    """What the files offer for choosing the params: the header's names, what each column holds, the stack's
    size, and which axes of the stack hold a column of numbers read as voxel indices."""
    nz, ny, nx = header.shape
    sizes = {"x": nx, "y": ny, "z": nz}
    parts: list[str] = []
    for (col, name), cells in list(zip(table.columns, zip(*table.values)))[:40]:
        numbers = [c for c in cells if isinstance(c, float)]
        texts = [c for c in cells if isinstance(c, str)]
        holds: list[str] = []
        if numbers:
            lo, hi = min(numbers), max(numbers)
            whole = "whole " if all(v == int(v) for v in numbers) else ""
            inside = [a for a in "xyz" if math.floor(lo + 0.5) >= 0 and math.floor(hi + 0.5) < sizes[a]]
            fits = f"inside the stack along {', '.join(inside)}" if inside else "inside the stack along no axis"
            holds.append(f"{len(numbers)} {whole}numbers, {lo:.6g} to {hi:.6g} (as voxel indices {fits})")
        if texts:
            holds.append(f"{len(texts)} texts, the first {texts[0][:40]!r}, the last {texts[-1][:40]!r}")
        if len(numbers) + len(texts) < len(cells):
            holds.append(f"{len(cells) - len(numbers) - len(texts)} empty")
        parts.append(f"{_letters(col)} {name[:60]!r}: {', '.join(holds)}")
    more = f" (the first 40 of {len(table.columns)})" if len(table.columns) > 40 else ""
    own = header.voxel_size_nm
    states = f"states a voxel size of {own} nm (ImageJ)" if own else "states no voxel size (no ImageJ calibration)"
    return (f"The table ({table.url}, sheet {table.sheet!r}) has its header in row {table.header_row} and "
            f"{len(table.rows)} filled rows below it; its columns{more}: {'; '.join(parts)}. The stack "
            f"({tiff_url}) is {nz} pages (z) of {ny} rows (y) by {nx} columns (x) and {states}")


def _ids(table: _Table, id_column: str | None, offered: str) -> np.ndarray:
    """The id of each row: its number in the sheet, or the number its cell in `id_column` gives."""
    if id_column is None:
        return np.array(table.rows, np.int64)
    ids: list[int] = []
    bad: list[str] = []
    for row, cell in zip(table.rows, table.column(id_column)):
        number = 0
        if isinstance(cell, float) and cell == int(cell):
            number = int(cell)
        elif isinstance(cell, str):
            found = re.search(r"(\d+)\s*$", cell)
            number = int(found.group(1)) if found else 0
        if not 1 <= number <= ID_MAX:
            bad.append(f"row {row}: {'empty' if cell is None else repr(cell)[:40]}")
        ids.append(number)
    if bad:
        raise ValueError(f"params.id_column {id_column!r}: {len(bad)} of {len(ids)} rows give no id there, the "
                         f"first: {'; '.join(bad[:3])}. An id is a whole number from 1 to {ID_MAX}, a number "
                         "cell or the digits a text ends with ('Nucleus_0012' is 12); without id_column a row's "
                         f"id is its number in the sheet. {offered}")
    seen: dict[int, int] = {}
    twice: list[str] = []
    for row, number in zip(table.rows, ids):
        if number in seen:
            twice.append(f"{number} in rows {seen[number]} and {row}")
        seen.setdefault(number, row)
    if twice:
        raise ValueError(f"params.id_column {id_column!r}: {len(twice)} rows repeat the id of an earlier row, the "
                         f"first: {'; '.join(twice[:3])}. Two points cannot share an id; without id_column a "
                         f"row's id is its number in the sheet. {offered}")
    return np.array(ids, np.int64)


class _Points:
    """The sheet's rows as voxels of the stack's grid: a point's voxel holds its id, every other voxel 0. Of two
    points in one voxel the lower id keeps it."""

    access: str = "file"        # the sheet is read at open; a read costs no bytes

    def __init__(self, at: np.ndarray, shape: tuple[int, int, int], voxel_size_nm: dict[str, float] | None) -> None:
        self.axes = "zyx"
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm = voxel_size_nm      # the grid's, as the TIFF itself states it; a param is not the file
        self.dtype = np.dtype("uint16" if int(at[:, 0].max()) <= np.iinfo(np.uint16).max else "uint32")
        self._at = at[np.argsort(-at[:, 0], kind="stable")]     # id, plane, row, column (int64), highest id first
        self.n_points = len(at)
        self.n_hidden = len(at) - len(np.unique(at[:, 1:], axis=0))     # points whose voxel a lower id holds

    def read(self, region: Region) -> np.ndarray:
        sel, picked = _selected(region, self.shape)          # an int out of range raises IndexError
        out = np.zeros(tuple(len(p) for p in picked), self.dtype)
        if out.size:
            lo = np.array([min(p[0], p[-1]) for p in picked])
            hi = np.array([max(p[0], p[-1]) + 1 for p in picked])
            pos = self._at[:, 1:]
            pts = self._at[np.all((pos >= lo) & (pos < hi), axis=1)]
            box = np.zeros(tuple(hi - lo), self.dtype)
            box[tuple((pts[:, 1:] - lo).T)] = pts[:, 0]     # assigned highest id first: the lowest stays
            out = box[np.ix_(*(np.arange(p.start, p.stop, p.step) - l for p, l in zip(picked, lo)))]
        # an axis indexed with an int is dropped, as numpy indexing does
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]


def _points(io: IO, table_url: str, tiff_url: str, header: _Header, params: dict) -> _Points:
    sheet = params.get("sheet")
    if sheet is not None and not isinstance(sheet, str):
        raise ValueError(f"params.sheet must be the name of a worksheet, a string, got {sheet!r}")
    table = _table(io, table_url, sheet)
    nz, ny, nx = header.shape
    offered = _offered(table, tiff_url, header)
    names = table.names()

    # the columns: one header name per axis of the stack
    axes = "xyz" if nz > 1 else "xy"
    missing = [f"params.{a}_column" for a in axes if params.get(f"{a}_column") is None]
    if params.get("unit") is None:
        missing.append("params.unit")
    if missing:
        raise ValueError(f"{', '.join(missing)} must be set: x_column, y_column and z_column each name the header "
                         "of the column that runs along that axis of the stack (x along a page's width, y down "
                         f"its height, z through its pages), and unit is one of {list(UNITS)}, what the three "
                         "columns count in: 'voxel' for indices of the stack's voxels from 0, 'um' for "
                         f"micrometres from the stack's first voxel. {offered}")
    if nz == 1 and params.get("z_column") is not None:
        raise ValueError(f"params.z_column is {params['z_column']!r}, and the stack has one page: there is no z "
                         f"to place along, every point is on plane 0. Leave z_column out. {offered}")
    chosen: dict[str, str] = {}
    for key in [f"{a}_column" for a in axes] + ["id_column"]:
        name = params.get(key)
        if name is None:
            continue
        if not isinstance(name, str) or names.count(name) != 1:
            hint = " (a header that YAML reads as a number or a boolean must be quoted)" \
                if not isinstance(name, str) else ""
            raise ValueError(f"params.{key} is {name!r}{hint}, and the header of the sheet names {names[:40]}: "
                             f"{key} is one of these, written as in the sheet. {offered}")
        chosen[key] = name
    placed = [chosen[f"{a}_column"] for a in axes]
    if len(set(placed)) != len(placed):
        raise ValueError(f"params {({f'{a}_column': chosen[f'{a}_column'] for a in axes})} name a column twice: "
                         f"each axis of the stack has a column of its own. {offered}")

    # the unit and, for micrometres, the size of a voxel
    unit, given, own = params["unit"], params.get("voxel_size_nm"), header.voxel_size_nm or {}
    if unit not in UNITS:
        raise ValueError(f"params.unit is {unit!r}; it is one of {list(UNITS)}: 'voxel' when the columns hold "
                         "indices of the stack's voxels from 0, 'um' when they hold micrometres from the stack's "
                         f"first voxel. {offered}")
    if unit == "voxel":
        if given is not None:
            raise ValueError(f"params.voxel_size_nm is {given!r} and params.unit is 'voxel': a table of voxel "
                             "indices is placed without a voxel size. Leave voxel_size_nm out, or set unit to "
                             f"'um' when the columns are micrometres. {offered}")
        step = {a: 1.0 for a in axes}
        counted = "voxels"
    else:
        if given is None:
            lacking = [a for a in axes if a not in own]
            if lacking:
                states = f"states only {own}" if own else "states no voxel size (it has no ImageJ calibration)"
                raise ValueError("params.voxel_size_nm is needed: params.unit is 'um' and the TIFF "
                                 f"{states}. Give {{x: , y: , z: }} in nanometres, the record's "
                                 f"imaging.voxel_size_nm. {offered}")
            nm = {a: own[a] for a in axes}
        else:
            if (not isinstance(given, dict) or set(given) != set("xyz")
                    or not all(_positive(v) for v in given.values())):
                raise ValueError("params.voxel_size_nm must be {x: , y: , z: } with three positive numbers of "
                                 f"nanometres, got {given!r}. {offered}")
            nm = {a: float(given[a]) for a in axes}
        step = {a: nm[a] / 1000 for a in axes}              # micrometres a voxel
        counted = "um"

    # every filled row is one point: a number in each of the chosen columns
    cells = {a: table.column(chosen[f"{a}_column"]) for a in axes}
    bad = [i for i in range(len(table.rows)) if not all(isinstance(cells[a][i], float) for a in axes)]
    if bad:
        def shown(i: int) -> str:
            return ", ".join(f"{chosen[f'{a}_column']!r} = " + ("empty" if cells[a][i] is None
                                                                   else repr(cells[a][i])[:30]) for a in axes)
        raise ValueError(f"{len(bad)} of {len(table.rows)} filled rows below the header have no number in one of "
                         f"the columns chosen, the first: {'; '.join(f'row {table.rows[i]}: {shown(i)}' for i in bad[:3])}. "
                         f"Every filled row below the header is one point. {offered}")
    ids = _ids(table, chosen.get("id_column"), offered)

    # a whole number of voxel sizes is a voxel's centre: voxel i holds (i - 0.5) to (i + 0.5) voxel sizes
    index = np.zeros((len(ids), 3))
    for k, a in enumerate("zyx"):
        if a in axes:
            index[:, k] = np.floor(np.array(cells[a], np.float64) / step[a] + 0.5)
    outside = np.flatnonzero(np.any((index < 0) | (index >= np.array(header.shape)), axis=1))
    if len(outside):
        def where(i: int) -> str:
            at = ", ".join(f"{chosen[f'{a}_column']!r} {cells[a][i]:.6g}" for a in axes)
            return (f"row {table.rows[i]}: {at} {counted} -> voxel (z {index[i, 0]:.0f}, y {index[i, 1]:.0f}, "
                    f"x {index[i, 2]:.0f})")
        sizes = "" if unit == "voxel" else (" with voxels of " + ", ".join(f"{a} {step[a] * 1000:g}" for a in axes)
                                            + " nm")
        raise ValueError(f"{len(outside)} of {len(ids)} points lie outside the stack's grid of {nz} x {ny} x {nx} "
                         f"voxels (z, y, x){sizes}, read with x_column {chosen['x_column']!r}, y_column "
                         f"{chosen['y_column']!r}" + (f", z_column {chosen['z_column']!r}" if nz > 1 else "")
                         + f" and unit {unit!r}; the first: {'; '.join(where(i) for i in outside[:3])}. The table is "
                         f"not this stack's, or a column is on the wrong axis, or the unit or the voxel size is "
                         f"not the table's. {offered}")
    return _Points(np.column_stack([ids, index.astype(np.int64)]), header.shape, header.voxel_size_nm)


def open_array(src: Source, io: IO) -> Array:
    tiffs: list[str] = []
    books: list[str] = []
    for url in src.urls:
        magic = _magic(io, url)
        if magic in TIFF_MAGIC:
            tiffs.append(url)
        elif magic == ZIP_MAGIC:
            books.append(url)
        else:
            raise ValueError(f"{url}: its first bytes are {magic!r}: neither a TIFF nor an .xlsx workbook (a zip, "
                             f"{ZIP_MAGIC!r}). This snippet reads one url, a TIFF stack, or two, a workbook of "
                             "points and the TIFF stack whose grid they are marked on")
    if (len(tiffs), len(books)) not in ((1, 0), (1, 1)):
        raise ValueError("this snippet reads one url, a TIFF stack, or two, an .xlsx workbook of points and the "
                         f"TIFF stack whose grid they are marked on; got {len(tiffs)} TIFF(s) and {len(books)} "
                         "workbook(s). Each workbook is its own label")
    header = _header(io, tiffs[0])
    if not books:
        set_ = [k for k in LABEL_PARAMS if k in src.params]
        if set_:
            raise ValueError(f"params {set_} are for a workbook of points; the only url is the TIFF stack "
                             f"{tiffs[0]}, which is read as it is stored")
        return _Stack(io, tiffs[0], header)
    return _points(io, books[0], tiffs[0], header, src.params)
