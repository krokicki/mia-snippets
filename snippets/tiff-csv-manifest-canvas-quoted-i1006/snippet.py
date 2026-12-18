"""Single-page TIFF files named by the rows of a CSV manifest, one file per z plane, grey (`zyx`) or colour
(`czyx`, the stored samples as c), where a name may hold spaces, parentheses or any other character a url has
to escape.

The one url is the manifest. `params.column` is the CSV column that holds each file's name and `params.files` the
file's path beside the manifest with `{name}` in it (`images/{name}.tif`), so no directory listing is needed. A
name is percent-encoded into the url (`a b(1)` becomes `a%20b%281%29`). `where` keeps the rows whose cells have
the given values (`{source: deepsea_phase, image_shape: "(904, 1224, 3)"}`). The rows are ordered by name.

An array has one shape, so every plane is `params.canvas` (height, width): a file's pixels sit unchanged at the
top left of its plane, pixel (y, x) of the file at (y, x) of the plane, and the rest of the plane is 0. Nothing is
cropped or resampled. With `shape_column` (a column holding each file's shape, `(h, w)` or `(h, w, samples)`) the
canvas is checked against every row at open, each file against its row at read, and the rows can be divided by
size into arrays with tight canvases: `oversize: skip` leaves out the rows that do not fit the canvas and
`larger_than` those that fit a smaller one. Rows that all have one shape need no `canvas`: it is that shape.

`open_array` stages the manifest and reads the first file's TIFF header (for the dtype and the samples). `read`
decodes the rows it is asked for: of a file stored in strips the strips that hold them (of an uncompressed one
those rows alone), of any other single-page layout the page. A file of at most 8 MiB is staged whole for that
(one request, and it stays in the dataset cache); a longer one is read by range.
"""
import csv
import re
from collections import Counter
from io import StringIO
from typing import Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
SHAPE = re.compile(r"\s*[(\[]?\s*(\d+)\s*[,x]\s*(\d+)\s*(?:[,x]\s*(\d+)\s*)?,?\s*[)\]]?\s*")
PLACEHOLDER = "{name}"
BLOCK = 1 << 20      # a header read by range costs the file's first block: a file up to this long is staged whole
PIECE = 8 * BLOCK    # a file up to this long is one request when staged whole and one per block by range: `read` stages it
LISTED = 40          # distinct values of a column, or sizes, that an error lists
WHOLE = -1           # the key under which a page that is not read by strip is kept
T = TypeVar("T")
HW = tuple[int, int]                                # height, width
Layout = tuple[int, int, int | None, np.dtype]      # a file's height, width, samples (None: grey) and dtype


def _quote(name: str) -> str:
    """`name` as one segment of a url path: every character but letters, digits and ._~- percent-encoded."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode("utf-8")) for c in name)


def _rows(text: str, url: str) -> list[dict[str, str]]:
    """The manifest's rows by column name; a row with more or fewer cells than the header raises."""
    reader = csv.reader(StringIO(text, newline=""), strict=True)   # a quoted cell keeps its line breaks
    header = next(reader, None)
    if not header or len(set(header)) != len(header):
        raise ValueError(f"{url}: the first line must name the columns, each once; got {header!r}")
    rows = []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        rows.append(dict(zip(header, cells)))
    return rows


def _counted(values: list[str]) -> str:
    """The distinct values with their row counts, for an error: `'bbbc009_dic' (5), 'deepsea_phase' (3655)`."""
    counts = sorted(Counter(values).items())
    more = f", and {len(counts) - LISTED} more" if len(counts) > LISTED else ""
    return ", ".join(f"{v!r} ({n})" for v, n in counts[:LISTED]) + more


def _offered(sizes: list[HW]) -> str:
    """Every size with its row count, for an error: `904x1224 (2010), 1024x1344 (1143)`."""
    counts = sorted(Counter(sizes).items())
    more = f", and {len(counts) - LISTED} more" if len(counts) > LISTED else ""
    return (", ".join(f"{h}x{w} ({n})" for (h, w), n in counts[:LISTED]) + more + f"; {len(counts)} sizes (height x "
            f"width) in {len(sizes)} rows, largest height {max(h for h, _ in sizes)}, largest width "
            f"{max(w for _, w in sizes)}")


def _hw(cell: str, column: str, name: str, url: str) -> HW:
    """(height, width) from a row's shape cell: `(h, w)`, `(h, w, samples)`, `[h, w]` or `hxw`."""
    m = SHAPE.fullmatch(cell)
    if not m:
        raise ValueError(f"{url}: column {column!r} holds {cell!r} for {name!r}, not a shape like '(1200, 1277)' "
                         "or '(258, 259, 3)' (height, width and, for colour, samples)")
    return int(m[1]), int(m[2])


def _fits(hw: HW, box: HW) -> bool:
    return hw[0] <= box[0] and hw[1] <= box[1]


def _select(rows: list[dict[str, str]], url: str, column: str, where: dict[str, list[str]],
            shape_column: str | None, canvas: HW | None, larger_than: HW | None, skip_oversize: bool,
            count: int | None) -> tuple[list[tuple[str, HW | None]], HW]:
    """(name, (height, width) from the manifest or None) of the array's files, ordered by name, and the canvas."""
    known = list(rows[0]) if rows else []
    for c in [column, *where, *([shape_column] if shape_column else [])]:
        if c not in known:
            raise ValueError(f"{url}: no column {c!r}; the manifest's columns are {known}")
    for c, wanted in where.items():
        present = {row[c] for row in rows}
        if absent := [v for v in wanted if v not in present]:
            raise ValueError(f"{url}: params.where asks for {absent} in column {c!r}, which holds "
                             f"{_counted([row[c] for row in rows])}")
    picked = [row for row in rows if all(row[c] in wanted for c, wanted in where.items())]
    if not picked:
        raise ValueError(f"{url}: no row has all the values of params.where {where}")
    for name in (row[column] for row in picked):
        if not name or name in (".", "..") or any(c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValueError(f"{url}: column {column!r} holds {name!r}, which is not a file's name (empty, a dot "
                             "name, or with a slash or a control character in it)")
    if shape_column is None:
        if canvas is None:
            raise ValueError(f"{url}: params.canvas [height, width] is needed, the shape of every plane: at least "
                             "the largest height and width among the array's files. Or name the column that holds "
                             f"each file's shape as params.shape_column; the manifest's columns are {known}")
        kept: list[tuple[str, HW | None]] = [(row[column], None) for row in picked]
    else:
        sized = [(row[column], _hw(row[shape_column], shape_column, row[column], url)) for row in picked]
        every = [hw for _, hw in sized]
        if larger_than is not None:
            sized = [(name, hw) for name, hw in sized if not _fits(hw, larger_than)]
        left = [hw for _, hw in sized]
        if canvas is None and len(set(left)) == 1:
            canvas = left[0]
        elif canvas is None and left:
            raise ValueError(f"{url}: the selected rows differ in size (column {shape_column!r}), and an array has "
                             "one shape. Give params.canvas [height, width], at least the largest height and width "
                             "(each file then lies at the top left of its plane with 0 beyond it), or select the "
                             "rows of one size with params.where on that column, or divide them with "
                             f"params.oversize and params.larger_than. They are {_offered(left)}")
        if canvas is not None and not skip_oversize and (big := [hw for hw in left if not _fits(hw, canvas)]):
            raise ValueError(f"{url}: {len(big)} of the selected rows are larger than params.canvas {canvas[0]}x"
                             f"{canvas[1]} (height x width, column {shape_column!r}); nothing is cropped, so give "
                             "a canvas that holds the largest file, or oversize: skip to leave such rows to "
                             f"another array. They are {_offered(left)}")
        kept = [(name, hw) for name, hw in sized if canvas is not None and _fits(hw, canvas)]
        if canvas is None or not kept:
            raise ValueError(f"{url}: no row is left by params.larger_than {larger_than} and params.canvas "
                             f"{canvas} with oversize: skip; the rows that params.where selects are "
                             f"{_offered(every)}")
    names = [name for name, _ in kept]
    if len(set(names)) != len(names):
        twice = sorted(n for n, k in Counter(names).items() if k > 1)
        raise ValueError(f"{url}: column {column!r} names {len(twice)} files twice among the selected rows, e.g. "
                         f"{twice[0]!r}")
    if count is not None and len(kept) != count:
        sizes = [hw for _, hw in kept if hw is not None]
        raise ValueError(f"{url}: {len(kept)} rows are selected, not params.count {count}: the manifest changed, "
                         "or the binding is wrong" + (f". They are {_offered(sizes)}" if sizes else ""))
    return sorted(kept), canvas


def _ranged(io: IO, url: str, whole: int) -> bool:
    """Whether the file at `url` is read by range: it is longer than `whole` and its host says how long it is."""
    try:
        fh = io.open(url)
    except NeedsFetch:
        return False
    try:
        return fh.seek(0, 2) > whole
    finally:
        fh.close()


def _use(io: IO, url: str, work: Callable[[tifffile.TiffFile], T], whole: int) -> T:
    """`work` on the TIFF at `url`, read by range; a file up to `whole` long, or one whose host serves no ranges,
    is staged whole (into the dataset cache) and read from there."""
    try:
        fh = io.open(url)
        try:
            if fh.seek(0, 2) > whole:
                fh.seek(0)
                with tifffile.TiffFile(fh) as tif:
                    return work(tif)
        finally:
            fh.close()
    except NeedsFetch:
        pass
    with tifffile.TiffFile(io.fetch(url)) as tif:
        return work(tif)


def _page(tif: tifffile.TiffFile, url: str) -> tuple[tifffile.TiffPage, str]:
    """The file's one page and its axes: YX, or YXS / SYX (colour). Anything else raises and says what the file is."""
    s, page = tif.series[0], tif.pages[0]
    if (len(tif.series) != 1 or len(tif.pages) != 1 or s.axes not in ("YX", "YXS", "SYX") or page.dtype is None
            or tuple(s.shape) != tuple(page.shape)):
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series and "
                         f"{len(tif.pages)} pages, dtype {page.dtype}; this snippet reads single-page YX (grey) or "
                         "YXS / SYX (colour) files only")
    return page, s.axes


def _layout(tif: tifffile.TiffFile, url: str) -> Layout:
    page, axes = _page(tif, url)
    samples = None if axes == "YX" else int(page.shape[axes.index("S")])
    return int(page.imagelength), int(page.imagewidth), samples, np.dtype(page.dtype).newbyteorder("=")


def _by_strip(page: tifffile.TiffPage, axes: str) -> bool:
    """Whether single strips of the page can be decoded: rows of whole pixels, one strip after the other."""
    return not page.is_tiled and not page.is_subsampled and axes != "SYX"


def _plain(page: tifffile.TiffPage) -> bool:
    """Whether the strips hold the samples as they are, so that single rows can be asked for."""
    return (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
            and page.bitspersample == page.dtype.itemsize * 8)


def _in_pieces(tif: tifffile.TiffFile, url: str) -> bool:
    """Whether a region of the file costs less than the file when it is read by range."""
    page, axes = _page(tif, url)
    return _by_strip(page, axes) and (_plain(page) or len(page.dataoffsets) > 1)


class _Planes:
    voxel_size_nm = None        # the manifest's files state none: their resolution tags are the writer's default 1

    def __init__(self, io: IO, files: list[tuple[str, HW | None]], canvas: HW):
        self._io, self._files, self._canvas = io, files, canvas
        url = files[0][0]
        first, pieces = _use(io, url, lambda tif: (_layout(tif, url), _in_pieces(tif, url)), BLOCK)
        self._samples, self.dtype = first[2], first[3]
        self._check(0, first)
        if self._samples is None:
            self.axes, self.shape = "zyx", (len(files), *canvas)
        else:
            self.axes, self.shape = "czyx", (self._samples, len(files), *canvas)
        # the first file's: a region costs the whole file when it is staged whole or is one compressed strip, and
        # the strips or rows that hold it when the file is read by range
        self.access = "chunk" if pieces and _ranged(io, url, PIECE) else "plane"
        self._kept: tuple[int, dict[int, np.ndarray]] = (-1, {})   # decoded strips of the last file read

    def _check(self, k: int, layout: Layout) -> None:
        """File k against its manifest row, the canvas and the array's first file."""
        url, listed = self._files[k]
        h, w, samples, dtype = layout
        if listed is not None and (h, w) != listed:
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), the manifest's shape column says "
                             f"{listed[0]}x{listed[1]}")
        if not _fits((h, w), self._canvas):
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas "
                             f"{self._canvas[0]}x{self._canvas[1]}; nothing is cropped, so give a canvas that holds "
                             "the largest file of the array")
        if samples != self._samples or dtype != self.dtype:
            raise ValueError(f"{url}: dtype {dtype} with {samples or 'no'} samples (colour) differs from the first "
                             f"file's ({self._files[0][0]}) {self.dtype} with {self._samples or 'no'} samples; all "
                             "files of one array must have one dtype and one number of samples, so select them "
                             "with params.where")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        csel = region.get("c", slice(None)) if self._samples is not None else None
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._part(range(len(self._files))[sel], csel, ysel, xsel)   # IndexError when out of range, like numpy
        parts = [self._part(k, csel, ysel, xsel) for k in range(len(self._files))[sel]]
        z_axis = 1 if isinstance(csel, slice) else 0
        if not parts:
            one = self._cut(np.broadcast_to(np.zeros((), self.dtype), (self._samples or 1, *self._canvas)),
                            csel, ysel, xsel).shape
            return np.empty(one[:z_axis] + (0,) + one[z_axis:], self.dtype)
        return np.stack(parts, axis=z_axis)

    @staticmethod
    def _cut(a: np.ndarray, csel: int | slice | None, ysel: int | slice | np.ndarray,
             xsel: int | slice) -> np.ndarray:
        """`a` (samples, rows, width) at (csel, ysel, xsel); grey (csel None) has one sample, which is dropped."""
        return a[0 if csel is None else csel][..., ysel, :][..., xsel]

    def _part(self, k: int, csel: int | slice | None, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (csel, ysel, xsel): the file where it lies, 0 beyond its height and width."""
        height, width = self._canvas
        ys = np.arange(height)[ysel]
        if ys.size == 0:
            return self._cut(np.empty((self._samples or 1, 0, width), self.dtype), csel, slice(None), xsel)
        lo, hi = int(ys.min()), int(ys.max()) + 1
        band = np.zeros((self._samples or 1, hi - lo, width), self.dtype)
        listed = self._files[k][1]
        if listed is None or lo < listed[0]:        # a row beyond a file whose height the manifest gives is 0
            rows = self._file_rows(k, lo, hi)       # (rows, w) or (rows, w, samples)
            if rows.ndim == 2:
                band[0, :rows.shape[0], :rows.shape[1]] = rows
            else:
                band[:, :rows.shape[0], :rows.shape[1]] = np.moveaxis(rows, 2, 0)
        return self._cut(band, csel, ys - lo, xsel)

    def _file_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k, as many of them as the file has: (rows, width) or (rows, width, samples)."""
        url = self._files[k][0]

        def rows(tif: tifffile.TiffFile) -> np.ndarray:
            page, axes = _page(tif, url)
            layout = _layout(tif, url)
            self._check(k, layout)
            h, w = layout[:2]
            if self._kept[0] != k:
                self._kept = (k, {})
            kept = self._kept[1]
            if lo >= h:
                return np.empty((0, w) if layout[2] is None else (0, w, layout[2]), self.dtype)
            top = min(hi, h)
            if not _by_strip(page, axes):       # tiles, or one plane per sample: the page is decoded whole
                if WHOLE not in kept:
                    a = np.asarray(page.asarray())
                    kept[WHOLE] = np.moveaxis(a, 0, 2) if axes == "SYX" else a
                return self._native(kept[WHOLE][lo:top])
            per = min(int(page.rowsperstrip), h)
            if len(page.dataoffsets) != -(-h // per) or len(page.databytecounts) != len(page.dataoffsets):
                raise ValueError(f"{url}: {len(page.dataoffsets)} strips of {per} rows do not make {h} rows")
            parts = []
            for s in range(lo // per, (top - 1) // per + 1):
                start, a, b = s * per, max(lo, s * per), min(top, s * per + per)
                parts.append(self._strip(tif, page, url, s, (min(per, h - start), w, *page.shape[2:]),
                                         a - start, b - start))
            return self._native(np.concatenate(parts))

        return _use(self._io, url, rows, PIECE)

    def _strip(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, url: str, s: int, shape: tuple[int, ...],
               a: int, b: int) -> np.ndarray:
        """Rows [a, b) of strip s, which holds `shape` (rows, width and, for colour, samples): their bytes alone
        when the strip is plain, else the decoded strip, kept while its file is the one being read."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if _plain(page):
            row = int(np.prod(shape[1:])) * page.dtype.itemsize
            if count < shape[0] * row:
                raise ValueError(f"{url}: strip {s} is {count} bytes, {shape[0]} rows of {shape[1]} need "
                                 f"{shape[0] * row}")
            fh.seek(offset + a * row)
            data = fh.read((b - a) * row)
            if len(data) != (b - a) * row:
                raise ValueError(f"{url}: strip {s} ends early")
            return np.frombuffer(data, np.dtype(page.dtype).newbyteorder(tif.byteorder)).reshape(b - a, *shape[1:])
        kept = self._kept[1]
        if s not in kept:
            fh.seek(offset)
            decoded = page.decode(fh.read(count), s)[0] if count else None
            if decoded is None:     # an empty segment: tifffile reads it as 0
                decoded = np.zeros(shape, page.dtype)
            if decoded.size != int(np.prod(shape)):
                raise ValueError(f"{url}: strip {s} decodes to {decoded.size} samples, not {shape[0]} rows of "
                                 f"{' x '.join(str(n) for n in shape[1:])}")
            kept[s] = decoded.reshape(shape)
        return kept[s][a:b]

    @staticmethod
    def _native(a: np.ndarray) -> np.ndarray:
        """A big-endian file's samples in this machine's byte order."""
        return a.astype(a.dtype.newbyteorder("="), copy=False)


def _box(value: object, what: str) -> HW:
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
    if not ok:
        raise ValueError(f"params.{what} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _column(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"params.{what} must be the name of a CSV column, got {value!r}")
    return value


def _where(value: object) -> dict[str, list[str]]:
    """params.where as {column: the values a row's cell may have}."""
    out: dict[str, list[str]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for column, wanted in value.items():
            values = wanted if isinstance(wanted, list) else [wanted]
            if not (isinstance(column, str) and column and values and all(isinstance(v, str) for v in values)):
                break
            out[column] = values
        else:
            return out
    raise ValueError("params.where must map column names to a string or a list of strings (quote numbers: cells "
                     f"are compared as text), got {value!r}")


def _template(value: object) -> str:
    """params.files, checked to be a path below the manifest's folder with one {name} in it."""
    ok = (isinstance(value, str) and value.count(PLACEHOLDER) == 1 and not value.startswith("/")
          and not any(part in ("", ".", "..") for part in value.split("/"))
          and re.fullmatch(r"[A-Za-z0-9._~/-]+", value.replace(PLACEHOLDER, "x")))
    if not ok:
        raise ValueError(f"params.files must be a file's path beside the manifest with {PLACEHOLDER} once in it, "
                         f"e.g. 'images/{PLACEHOLDER}.tif' (letters, digits and ._~-/ only, no '..'), got {value!r}")
    return str(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    column, template = _column(p.get("column"), "column"), _template(p.get("files"))
    canvas = _box(p["canvas"], "canvas") if p.get("canvas") is not None else None
    shape_column = _column(p["shape_column"], "shape_column") if p.get("shape_column") is not None else None
    larger_than = _box(p["larger_than"], "larger_than") if p.get("larger_than") is not None else None
    if p.get("oversize") not in (None, "skip"):
        raise ValueError(f"params.oversize must be 'skip' when given, got {p['oversize']!r}")
    if shape_column is None and (larger_than is not None or p.get("oversize") is not None):
        raise ValueError("params.larger_than and params.oversize select rows by their shape, so they need "
                         "params.shape_column")
    if p.get("oversize") is not None and canvas is None:
        raise ValueError("params.oversize: skip leaves out the rows that do not fit params.canvas, so it needs one")
    if larger_than is not None and canvas is not None and _fits(canvas, larger_than):
        raise ValueError(f"params.canvas {list(canvas)} fits in params.larger_than {list(larger_than)}, so no file "
                         "can be both larger than the one and within the other")
    count = p.get("count")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    rows = _rows(io.fetch(url).read_text(encoding="utf-8-sig"), url)
    chosen, plane = _select(rows, url, column, _where(p.get("where")), shape_column, canvas, larger_than,
                            p.get("oversize") == "skip", count)
    folder = url[:url.rindex("/") + 1]
    return _Planes(io, [(folder + template.replace(PLACEHOLDER, _quote(name)), hw) for name, hw in chosen], plane)
