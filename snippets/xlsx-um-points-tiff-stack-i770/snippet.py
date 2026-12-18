"""A grey TIFF z-stack (one page per z plane), or the points an Excel workbook (.xlsx) lists for it in
micrometres, as a label on the stack's grid.

Written for IDR idr0075 (honey bee mushroom body, two-photon): `Raw Images/MicroglomeruliBee<n>.tif`, 101
uncompressed uint16 pages of 512 x 512 with no calibration in the file, and `Processed Data/MGcoordinatesBee<n>.xlsx`,
one sheet without a header row whose every row is one microglomerulus centre: columns A, B, C = x, y, z in
micrometres.

Stack form (`urls: [<the TIFF>]`, no params): the pages as `zyx`, values and dtype as stored. A page stored raw
in one run is read by range, only the rows a region needs.

Label form (`urls: [<the workbook>, <the TIFF>]`, in either order, told apart by their first bytes): an integer
`zyx` array of the stack's shape, read from the TIFF's header. 0 where there is no point; the voxel of a point
holds its row number in the sheet (from 1, as Excel shows it). A point at (x, y, z) micrometres is in the voxel
(plane, row, column) = (round(z / dz), round(y / dy), round(x / dx)): whole multiples of the voxel size are voxel
centres. The voxel size is the TIFF's own ImageJ calibration, or `params.voxel_size_nm` where the TIFF has none.

The workbook is a zip of XML parts; it is read with `zipfile` and `expat`, the sheet as a stream. `open_array`
reads the TIFF's header and, for a label, the whole sheet, and checks every row against the grid.
"""
import math
import posixpath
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
LABEL_PARAMS = ("voxel_size_nm", "radius_um", "sheet")
WORKBOOK_MAX = 64 << 20     # bytes of the .xlsx: a points table is some hundred kB
SHEET_MAX = 512 << 20       # bytes of one sheet's XML, inflated
SHEET_ROWS = 1_048_576      # Excel's last row
RADIUS_VOXELS = 64          # the reach of params.radius_um along the finest axis

Region = dict[str, int | slice]
Attrs = dict[str, str]


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _magic(io: IO, url: str) -> bytes:
    with _file(io, url) as fh:
        return fh.read(4)


# ---------------------------------------------------------------------------------------------------- the TIFF

@dataclass(frozen=True)
class _Header:
    shape: tuple[int, int, int]             # pages, rows, columns
    dtype: np.dtype                         # in the machine's byte order
    stored: np.dtype                        # in the file's byte order
    offsets: tuple[int, ...] | None         # where each page's rows start, when every page is stored raw in one run
    voxel_size_nm: dict[str, float] | None  # the file's ImageJ calibration, the axes it gives; else None


def _data_offset(page: tifffile.TiffPage | tifffile.TiffFrame, nbytes: int) -> int | None:
    """File offset of a page's pixel block when it is stored raw in one run of `nbytes`, so that its rows can be
    read by range; None for a compressed, tiled or scattered page."""
    key = page.keyframe
    if key.compression != 1 or key.predictor != 1 or key.fillorder != 1 or key.is_tiled:
        return None
    offsets, counts = page.dataoffsets, page.databytecounts     # strips, in row order
    if not offsets or len(offsets) != len(counts) or sum(counts) != nbytes:
        return None
    if any(o + c != nxt for o, c, nxt in zip(offsets, counts, offsets[1:])):
        return None
    return int(offsets[0])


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
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        series, pages = tif.series, tif.pages
        s = series[0] if series else None
        planes = (int(s.shape[0]) if len(s.shape) == 3 else 1) if s is not None else 0
        if s is None or len(series) != 1 or s.axes not in STACK_AXES or len(pages) != planes:
            first = f"the first with axes {s.axes!r} {tuple(s.shape)}" if s is not None else "none to read"
            raise ValueError(f"{url}: the TIFF has {len(pages)} page(s) in {len(series)} series, {first}; this "
                             "snippet reads one grey stack with one page per z plane (tifffile axes YX, ZYX, IYX "
                             "or QYX), not channels, RGB samples, time points or a stack with one IFD for all planes")
        ny, nx = (int(n) for n in s.shape[-2:])
        dtype = np.dtype(s.dtype)
        found = [_data_offset(pages[k], ny * nx * dtype.itemsize) for k in range(planes)]
        offsets = None if any(o is None for o in found) else tuple(int(o) for o in found if o is not None)
        return _Header((planes, ny, nx), dtype.newbyteorder("="), dtype.newbyteorder(tif.byteorder), offsets,
                       _calibration(tif, planes))


def _picked(sel: int | slice, n: int) -> range:
    """The indices of an axis of length n that an int or a slice selects, as numpy would."""
    if isinstance(sel, slice):
        return range(n)[sel]
    k = range(n)[sel]           # IndexError when out of range, like numpy
    return range(k, k + 1)


class _Stack:
    """The stack form: the pages of one TIFF as zyx, values and dtype as stored."""

    def __init__(self, io: IO, url: str, header: _Header) -> None:
        self._io, self._url, self._header = io, url, header
        self._last: tuple[int, np.ndarray] | None = None    # the last page decoded whole (compressed pages only)
        self.axes = "zyx"
        self.shape: tuple[int, ...] = header.shape
        self.dtype = header.dtype
        self.voxel_size_nm = header.voxel_size_nm
        self.access = "chunk" if header.offsets is not None else "plane"    # rows by range, or a page decoded whole

    def read(self, region: Region) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in "zyx")
        if isinstance(z, slice):
            planes = [self._plane(k, y, x) for k in range(nz)[z]]
            return np.stack(planes) if planes else np.empty((0, ny, nx), self.dtype)[:, y, x]
        return self._plane(range(nz)[z], y, x)      # IndexError when out of range, like numpy

    def _plane(self, k: int, y: int | slice, x: int | slice) -> np.ndarray:
        _, ny, nx = self.shape
        if self._header.offsets is None:
            return self._decoded(k)[y, x].copy()
        rows = _picked(y, ny)
        if len(rows) == 0:
            return np.empty((ny, nx), self.dtype)[y, x]
        lo, hi = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        stored = self._header.stored
        with _file(self._io, self._url) as fh:
            fh.seek(self._header.offsets[k] + lo * nx * stored.itemsize)
            buf = fh.read((hi - lo) * nx * stored.itemsize)
        if len(buf) != (hi - lo) * nx * stored.itemsize:
            raise ValueError(f"{self._url}: the file ends inside the pixels of page {k}")
        block = np.frombuffer(buf, stored).reshape(hi - lo, nx)
        if not isinstance(y, slice):
            return block[0, x].astype(self.dtype)
        return block[np.arange(rows.start, rows.stop, rows.step) - lo][:, x].astype(self.dtype)

    def _decoded(self, k: int) -> np.ndarray:
        """Page k decoded whole, for a file whose pages are compressed, tiled or in several runs."""
        if self._last is None or self._last[0] != k:
            with _file(self._io, self._url) as fh, tifffile.TiffFile(fh) as tif:
                a = np.asarray(tif.pages[k].asarray())
            if a.shape != self.shape[1:]:
                raise ValueError(f"{self._url}: page {k} is {a.shape}, not the stack's {self.shape[1:]}")
            self._last = (k, a.astype(self.dtype, copy=False))
        return self._last[1]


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
    if info.file_size > SHEET_MAX:
        raise ValueError(f"{url}: part {name!r} is {info.file_size} bytes of XML, more than {SHEET_MAX}")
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


def _sheets(book: zipfile.ZipFile, url: str) -> list[tuple[str, str]]:
    """(name, part) of the workbook's worksheets, in the order of its tabs; chart sheets are not listed."""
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
    return [(name, rels[rid][1]) for name, rid in tabs if rid in rels and rels[rid][0].endswith("/worksheet")]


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
    """Handlers that collect a worksheet's rows of points: (row number, x, y, z), the three numbers as the
    cells of columns A, B and C state them. A row without any filled cell is not a point and is passed over;
    every other row must be three numbers in A, B, C and nothing else."""

    def __init__(self, what: str) -> None:
        self.what = what
        self.rows: list[tuple[int, float, float, float]] = []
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

    def _close_row(self) -> None:
        numbers: list[float] = []
        for col in (1, 2, 3):
            kind, value = self._cells.get(col, ("", ""))
            try:
                v = float(value) if kind == "n" else math.nan
            except ValueError:
                v = math.nan
            numbers.append(v)
        if len(self._cells) != 3 or not all(math.isfinite(v) for v in numbers):
            kinds = {"n": "number", "s": "text (shared string)", "str": "text (formula)", "inlineStr": "text",
                     "b": "boolean", "e": "error", "d": "date"}
            cells = ", ".join(f"{_letters(c)}{self._row} = {v[:30]!r} ({kinds.get(k, k)})"
                              for c, (k, v) in sorted(self._cells.items())[:8])
            raise ValueError(f"{self.what}: row {self._row} is not three numbers in columns A, B and C (x, y, z in "
                             f"micrometres): its filled cells are {cells}. This snippet reads a sheet without a "
                             "header row whose every filled row is one point and that has no other column")
        self.rows.append((self._row, numbers[0], numbers[1], numbers[2]))


def _table(io: IO, url: str, sheet: object) -> tuple[np.ndarray, str]:
    """((row number, x, y, z) per point, float64, x y z in the sheet's micrometres; the sheet's name)."""
    with _file(io, url) as fh:
        if fh.seek(0, 2) > WORKBOOK_MAX:
            raise ValueError(f"{url}: {fh.tell()} bytes, more than {WORKBOOK_MAX}: not a points table")
        fh.seek(0)
        try:
            book = zipfile.ZipFile(fh)
        except zipfile.BadZipFile as e:
            raise ValueError(f"{url}: not a zip ({e}); an .xlsx workbook is one") from None
        with book:
            try:
                sheets = _sheets(book, url)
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
                rows = _SheetRows(f"{url} (sheet {name!r})")
                with _member(book, part, url) as part_fh:
                    _parse(part_fh, f"{url}::{part}", rows.start, rows.end, rows.text)
            except (zipfile.BadZipFile, zlib.error, EOFError) as e:     # a part whose CRC or deflate stream is wrong
                raise ValueError(f"{url}: a damaged workbook: {e}") from None
    if not rows.rows:
        raise ValueError(f"{url}: sheet {name!r} has no filled row: no points")
    return np.array(rows.rows, np.float64), name


# ---------------------------------------------------------------------------------------------------- the label

def _positive(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


class _Points:
    """The sheet's rows as voxels of the stack's grid. Row n of the sheet marks its voxel with n; a voxel that
    several rows could mark keeps the nearest row's number, the lowest on a tie, so of two rows in one voxel the
    first."""

    access: str = "file"        # the sheet is read at open; a read costs no bytes

    def __init__(self, at: np.ndarray, shape: tuple[int, int, int], step_um: tuple[float, float, float],
                 radius_um: float, voxel_size_nm: dict[str, float] | None) -> None:
        self.axes = "zyx"
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm = voxel_size_nm      # the grid's, as the TIFF itself states it; a param is not the file
        self.dtype = np.dtype("uint16" if int(at[:, 0].max()) <= np.iinfo(np.uint16).max else "uint32")
        self._at = at                           # id, plane, row, column per point (int64), by id
        self._step, self._radius = step_um, radius_um
        self._reach = tuple(int(radius_um / s + 1e-9) for s in step_um)     # voxels a ball reaches along z, y, x
        self.n_points = len(at)
        self.n_hidden = len(at) - len(np.unique(at[:, 1:], axis=0))         # rows whose voxel an earlier row holds

    def _paint(self, lo: tuple[int, int, int], hi: tuple[int, int, int]) -> np.ndarray:
        """The box lo..hi-1 (z, y, x)."""
        out = np.zeros(tuple(h - l for l, h in zip(lo, hi)), self.dtype)
        pos = self._at[:, 1:]
        near = np.all((pos >= np.array(lo) - self._reach) & (pos < np.array(hi) + self._reach), axis=1)
        pts = self._at[near]
        if self._radius == 0:
            pts = pts[::-1]                                 # assigned last to first: the lowest id stays
            out[pts[:, 1] - lo[0], pts[:, 2] - lo[1], pts[:, 3] - lo[2]] = pts[:, 0]
            return out
        nearest = np.full(out.shape, np.inf)                # squared distance (um) to the voxel's point so far
        r2 = self._radius ** 2 * (1 + 1e-9)
        for k, *centre in pts.tolist():                     # by id: on equal distance the lower id is kept
            box = tuple(slice(max(c - r, l) - l, min(c + r + 1, h) - l)
                        for c, r, l, h in zip(centre, self._reach, lo, hi))
            zz, yy, xx = np.ogrid[box]
            d = (((zz + lo[0] - centre[0]) * self._step[0]) ** 2 + ((yy + lo[1] - centre[1]) * self._step[1]) ** 2
                 + ((xx + lo[2] - centre[2]) * self._step[2]) ** 2)
            take = (d <= r2) & (d < nearest[box])
            nearest[box][take] = d[take]
            out[box][take] = k
        return out

    def read(self, region: Region) -> np.ndarray:
        sel = [region.get(a, slice(None)) for a in self.axes]
        picked = [_picked(s, n) for s, n in zip(sel, self.shape)]       # an int out of range raises IndexError
        if not all(len(p) for p in picked):
            out = np.zeros(tuple(len(p) for p in picked), self.dtype)
        else:
            lo = tuple(min(p[0], p[-1]) for p in picked)
            hi = tuple(max(p[0], p[-1]) + 1 for p in picked)
            box = self._paint(lo, hi)
            out = box[np.ix_(*(np.arange(p.start, p.stop, p.step) - l for p, l in zip(picked, lo)))]
        # an axis indexed with an int is dropped, as numpy indexing does
        return out[tuple(slice(None) if isinstance(s, slice) else 0 for s in sel)]


def _spans(um: np.ndarray, shape: tuple[int, int, int]) -> str:
    """What the table and the stack offer for choosing a voxel size: the span of each column and the stack's
    extent, with the least voxel size that puts every row inside the grid."""
    parts = []
    for a, col, n in (("x", 0, shape[2]), ("y", 1, shape[1]), ("z", 2, shape[0])):
        lo, hi = float(um[:, col].min()), float(um[:, col].max())
        least = max(hi, 0.0) * 1000 / (n - 0.5)
        parts.append(f"{a} {lo:.6g} to {hi:.6g} um over {n} voxels (inside from {least:.6g} nm a voxel)")
    return "; ".join(parts)


def _points(io: IO, table_url: str, tiff_url: str, header: _Header, params: dict) -> _Points:
    radius = params.get("radius_um", 0)
    if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius < 0:
        raise ValueError(f"params.radius_um must be a number of micrometres >= 0, got {radius!r}")
    sheet = params.get("sheet")
    if sheet is not None and not isinstance(sheet, str):
        raise ValueError(f"params.sheet must be the name of a worksheet, a string, got {sheet!r}")
    table, name = _table(io, table_url, sheet)
    ids, um = table[:, 0].astype(np.int64), table[:, 1:]
    nz, ny, nx = header.shape
    offered = (f"The table ({table_url}, sheet {name!r}, {len(um)} rows) spans {_spans(um, header.shape)}; the "
               f"stack is {tiff_url}")

    given, own = params.get("voxel_size_nm"), header.voxel_size_nm or {}
    if given is None:
        missing = [a for a in "xyz" if a not in own and not (a == "z" and nz == 1)]
        if missing:
            states = f"states only {own}" if own else "states no voxel size (it has no ImageJ calibration)"
            raise ValueError(f"params.voxel_size_nm is needed: the table is in micrometres and the TIFF {states}. "
                             "Give {x: , y: , z: } in nanometres, the record's imaging.voxel_size_nm. " + offered)
        nm = {a: own.get(a, 1.0) for a in "xyz"}       # the z of a one-plane stack is not used: every z is plane 0
    else:
        if not isinstance(given, dict) or set(given) != set("xyz") or not all(_positive(v) for v in given.values()):
            raise ValueError("params.voxel_size_nm must be {x: , y: , z: } with three positive numbers of "
                             f"nanometres, got {given!r}. " + offered)
        nm = {a: float(given[a]) for a in "xyz"}
    step = (nm["z"] / 1000, nm["y"] / 1000, nm["x"] / 1000)               # micrometres a voxel, z y x
    if radius / min(step) > RADIUS_VOXELS:
        raise ValueError(f"params.radius_um {radius!r} is more than {RADIUS_VOXELS} voxels of "
                         f"{min(step):g} um; a mark of a point, not a region")

    # whole multiples of the voxel size are voxel centres: voxel i holds (i - 0.5) to (i + 0.5) voxel sizes
    index = np.floor(um[:, ::-1] / np.array(step) + 0.5)                   # z, y, x
    if nz == 1:
        index[:, 0] = 0
    outside = np.flatnonzero(np.any((index < 0) | (index >= np.array(header.shape)), axis=1))
    if len(outside):
        first = "; ".join(f"row {ids[i]}: x {um[i, 0]:.6g}, y {um[i, 1]:.6g}, z {um[i, 2]:.6g} um -> voxel "
                          f"(z {index[i, 0]:.0f}, y {index[i, 1]:.0f}, x {index[i, 2]:.0f})" for i in outside[:3])
        raise ValueError(f"{len(outside)} of {len(um)} points lie outside the stack's grid of {nz} x {ny} x {nx} "
                         f"voxels (z, y, x) with voxels of {nm['x']:g} x {nm['y']:g} x {nm['z']:g} nm (x, y, z), "
                         f"the first: {first}. The table is not this stack's, or the voxel size is not its own. "
                         + offered)
    at = np.column_stack([ids, index.astype(np.int64)])
    return _Points(at, header.shape, step, float(radius), header.voxel_size_nm)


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
