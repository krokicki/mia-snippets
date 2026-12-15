"""Single-page grey TIFF files named by the rows of a CSV manifest, one file per z plane (`zyx`), where the
manifest says nothing about the files' sizes and the sizes differ.

The one url is the manifest. `params.column` is the CSV column that holds each file's name and `params.files` the
file's path beside the manifest with `{name}` in it (`images/{name}.tif`), so no directory listing is needed. A
name is percent-encoded into the url (`DCS1+IAA` becomes `DCS1%2BIAA`). `where` keeps the rows whose cells have
the given values. The rows are ordered by name.

`open_array` measures: it reads the TIFF header of one file per selected row (`params.sizes`, the path of the
files to measure, by default `files` itself) and so knows every row's height and width. `size` then says which
rows the array holds: `[height, width]` takes the files of exactly that size, each plane its file and nothing
added; `canvas` takes all of them on planes of the largest height and the largest width, each file unchanged at
the top left of its plane and 0 beyond it. `within` and `larger_than` divide the rows by measured size first.

`read` decodes the rows it is asked for: of an uncompressed file those rows, of a compressed one the strips that
hold them. A file of at most 8 MiB is staged whole for that (one request, and it stays in the dataset cache); a
longer one is read by range.
"""
import csv
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
PLACEHOLDER = "{name}"
BLOCK = 1 << 20      # a header read by range costs the file's first block: a file up to this long is staged whole
PIECE = 8 * BLOCK    # a file up to this long is one request when staged whole and one per block by range: `read` stages it
PARALLEL = 4         # headers measured at once
LISTED = 40          # distinct values of a column that an error lists
T = TypeVar("T")
Header = tuple[int, int, np.dtype]     # a file's height, width and dtype


def _quote(name: str) -> str:
    """`name` as one segment of a url path: every character but letters, digits and ._~- percent-encoded."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode("utf-8")) for c in name)


def _rows(text: str, url: str) -> list[dict[str, str]]:
    """The manifest's rows by column name; a row with more or fewer cells than the header raises."""
    reader = csv.reader(text.splitlines(), strict=True)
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
    """The distinct values with their row counts, for an error: `literature (107), NAS_gold (114)`."""
    counts = sorted(Counter(values).items())
    more = f", and {len(counts) - LISTED} more" if len(counts) > LISTED else ""
    return ", ".join(f"{v!r} ({n})" for v, n in counts[:LISTED]) + more


def _names(rows: list[dict[str, str]], url: str, column: str, where: dict[str, list[str]]) -> list[str]:
    """The names of the rows that `where` keeps, sorted."""
    known = list(rows[0]) if rows else []
    for c in [column, *where]:
        if c not in known:
            raise ValueError(f"{url}: no column {c!r}; the manifest's columns are {known}")
    for c, wanted in where.items():
        present = {row[c] for row in rows}
        if absent := [v for v in wanted if v not in present]:
            raise ValueError(f"{url}: params.where asks for {absent} in column {c!r}, which holds "
                             f"{_counted([row[c] for row in rows])}")
    names = sorted(row[column] for row in rows if all(row[c] in wanted for c, wanted in where.items()))
    if not names:
        raise ValueError(f"{url}: no row has all the values of params.where {where}")
    for name in names:
        if not name or name in (".", "..") or any(c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValueError(f"{url}: column {column!r} holds {name!r}, which is not a file's name (empty, a dot "
                             "name, or with a slash or a control character in it)")
    if len(set(names)) != len(names):
        twice = sorted(n for n, k in Counter(names).items() if k > 1)
        raise ValueError(f"{url}: column {column!r} names {len(twice)} files twice among the selected rows, e.g. "
                         f"{twice[0]!r}")
    return names


def _together(work: Callable[[str], T], items: list[str]) -> list[T]:
    """`work` on each item, several at once when there are several; the results in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(work, items))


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


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The file's one page: grey, in strips. Anything else raises and says what the file is."""
    s, page = tif.series[0], tif.pages[0]
    if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX" or page.is_tiled or page.dtype is None:
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series and "
                         f"{len(tif.pages)} pages, {'tiles' if page.is_tiled else 'strips'}, dtype {page.dtype}; "
                         "this snippet reads single-page grey (YX) files stored in strips only")
    return page


def _header(tif: tifffile.TiffFile, url: str) -> Header:
    page = _page(tif, url)
    return int(page.imagelength), int(page.imagewidth), np.dtype(page.dtype).newbyteorder("=")


def _fits(hw: tuple[int, int], box: tuple[int, int]) -> bool:
    return hw[0] <= box[0] and hw[1] <= box[1]


def _offered(sizes: list[tuple[int, int]]) -> str:
    """Every measured size with its file count, for an error: `207x208 (1), 300x300 (8)`."""
    counts = sorted(Counter(sizes).items())
    return (", ".join(f"{h}x{w} ({n})" for (h, w), n in counts) + f"; {len(counts)} sizes (height x width) in "
            f"{len(sizes)} files, largest height {max(h for h, _ in sizes)}, largest width {max(w for _, w in sizes)}")


def _choose(sizes: list[tuple[int, int]], url: str, size: tuple[int, int] | str | None,
            within: tuple[int, int] | None, larger_than: tuple[int, int] | None) -> list[int]:
    """The indexes of the rows the array holds, by their measured sizes."""
    kept = [i for i, hw in enumerate(sizes) if (within is None or _fits(hw, within))
            and (larger_than is None or not _fits(hw, larger_than))]
    if not kept:
        raise ValueError(f"{url}: no file is within params.within {within} and larger than params.larger_than "
                         f"{larger_than}; the files of the selected rows measure {_offered(sizes)}")
    left = [sizes[i] for i in kept]
    if size == "canvas":
        return kept
    if size is None:
        if len(set(left)) > 1:
            raise ValueError(f"{url}: the files differ in size, and an array has one shape. Give params.size: "
                             "[height, width] for the files of one size as they are (one array per size), or "
                             "'canvas' for all of them on planes of the largest height and width with 0 beyond "
                             "each file (params.within and params.larger_than divide them into several "
                             f"canvases). They measure {_offered(left)}")
        return kept
    exact = [i for i in kept if sizes[i] == size]
    if not exact:
        raise ValueError(f"{url}: no file measures params.size {size[0]}x{size[1]} (height x width); the files "
                         f"measure {_offered(left)}")
    return exact


class _Planes:
    voxel_size_nm = None        # the manifest has none, and these files' resolution tags are the writer's default 1

    def __init__(self, io: IO, urls: list[str], sizes: list[tuple[int, int]], plane: tuple[int, int],
                 dtype: np.dtype | None):
        self._io, self._urls, self._sizes, self._cast = io, urls, sizes, dtype is not None
        first, pieces = _use(io, urls[0], lambda tif: (_header(tif, urls[0]), self._in_pieces(_page(tif, urls[0]))),
                             BLOCK)
        self._check(0, first)
        self.dtype = dtype if dtype is not None else first[2]
        self.axes, self.shape = "zyx", (len(urls), *plane)
        # the first file's: a region costs the whole file when it is staged whole or is one compressed strip, and
        # the strips or rows that hold it when the file is read by range
        self.access = "chunk" if pieces and _ranged(io, urls[0], PIECE) else "plane"
        self._strips: tuple[int, dict[int, np.ndarray]] = (-1, {})   # decoded strips of the last file read

    @staticmethod
    def _plain(page: tifffile.TiffPage) -> bool:
        """Whether the strips hold the samples as they are, so that single rows can be asked for."""
        return (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
                and page.bitspersample == page.dtype.itemsize * 8)

    @classmethod
    def _in_pieces(cls, page: tifffile.TiffPage) -> bool:
        return cls._plain(page) or len(page.dataoffsets) > 1

    def _check(self, k: int, header: Header) -> None:
        """File k against what was measured for its row, and (with params.dtype) against what can be converted."""
        if header[:2] != self._sizes[k]:
            raise ValueError(f"{self._urls[k]}: the file is {header[0]}x{header[1]} (height x width), but the file "
                             f"measured for its row (params.sizes) is {self._sizes[k][0]}x{self._sizes[k][1]}: "
                             "the two are not on one grid, so leave out params.sizes and measure these files")
        if self._cast and header[2].kind not in "iub":
            raise ValueError(f"{self._urls[k]}: dtype {header[2]}; params.dtype converts whole numbers only")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._part(range(len(self._urls))[sel], ysel, xsel)   # IndexError when out of range, like numpy
        parts = [self._part(k, ysel, xsel) for k in range(len(self._urls))[sel]]
        if not parts:
            return np.empty((0, *np.empty(self.shape[1:], bool)[ysel][..., xsel].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (ysel, xsel): the file where it lies, 0 beyond its height and width."""
        height, width = self.shape[1:]
        ys = np.arange(height)[ysel]
        if ys.size == 0:
            return np.empty((height, width), self.dtype)[ysel][..., xsel]
        lo, hi = int(ys.min()), int(ys.max()) + 1
        band = np.zeros((hi - lo, width), self.dtype)
        h, w = self._sizes[k]
        if lo < h:
            band[:min(hi, h) - lo, :w] = self._file_rows(k, lo, min(hi, h))
        return band[ys - lo][..., xsel]

    def _file_rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k in the array's dtype."""
        url = self._urls[k]

        def rows(tif: tifffile.TiffFile) -> np.ndarray:
            page = _page(tif, url)
            header = _header(tif, url)
            self._check(k, header)
            if not self._cast and header[2] != self.dtype:
                raise ValueError(f"{url}: dtype {header[2]}, the array's first file has {self.dtype}; give "
                                 "params.dtype to read whole-number files of several dtypes as one (a value that "
                                 "does not fit it raises)")
            h, w = header[:2]
            per = min(int(page.rowsperstrip), h)
            if len(page.dataoffsets) != -(-h // per) or len(page.databytecounts) != len(page.dataoffsets):
                raise ValueError(f"{url}: {len(page.dataoffsets)} strips of {per} rows do not make {h} rows")
            if self._strips[0] != k:
                self._strips = (k, {})
            parts = []
            for s in range(lo // per, (hi - 1) // per + 1):
                top, a, b = s * per, max(lo, s * per), min(hi, s * per + per)
                parts.append(self._strip(tif, page, url, s, min(per, h - top), w, a - top, b - top))
            return self._as_dtype(np.concatenate(parts), url)

        return _use(self._io, url, rows, PIECE)

    def _strip(self, tif: tifffile.TiffFile, page: tifffile.TiffPage, url: str, s: int, rows: int, w: int,
               a: int, b: int) -> np.ndarray:
        """Rows [a, b) of strip s, which holds `rows` rows: their bytes alone when the strip is plain, else the
        decoded strip, kept while its file is the one being read."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if self._plain(page):
            item = page.dtype.itemsize
            if count < rows * w * item:
                raise ValueError(f"{url}: strip {s} is {count} bytes, {rows} rows of {w} need {rows * w * item}")
            fh.seek(offset + a * w * item)
            data = fh.read((b - a) * w * item)
            if len(data) != (b - a) * w * item:
                raise ValueError(f"{url}: strip {s} ends early")
            return np.frombuffer(data, np.dtype(page.dtype).newbyteorder(tif.byteorder)).reshape(b - a, w)
        kept = self._strips[1]
        if s not in kept:
            fh.seek(offset)
            decoded = page.decode(fh.read(count), s)[0] if count else None
            if decoded is None:     # an empty segment: tifffile reads it as 0
                decoded = np.zeros((rows, w), page.dtype)
            if decoded.size != rows * w:
                raise ValueError(f"{url}: strip {s} decodes to {decoded.size} samples, not {rows} rows of {w}")
            kept[s] = decoded.reshape(rows, w)
        return kept[s][a:b]

    def _as_dtype(self, a: np.ndarray, url: str) -> np.ndarray:
        """`a` in the array's dtype; with params.dtype a file of another whole-number dtype is converted when
        every value read fits."""
        a = a.astype(a.dtype.newbyteorder("="), copy=False)     # a big-endian file's samples in this machine's order
        if a.dtype == self.dtype:
            return a
        info = np.iinfo(self.dtype) if self.dtype.kind in "iu" else None
        if info is None or int(a.min()) < info.min or int(a.max()) > info.max:
            raise ValueError(f"{url}: dtype {a.dtype} with values {a.min()} to {a.max()} cannot be read as "
                             f"params.dtype {self.dtype} unchanged")
        return a.astype(self.dtype)


def _box(value: object, what: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
    if not ok:
        raise ValueError(f"params.{what} must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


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


def _template(value: object, what: str) -> str:
    """A path below the manifest's folder with one {name} in it."""
    ok = (isinstance(value, str) and value.count(PLACEHOLDER) == 1 and not value.startswith("/")
          and not any(part in ("", ".", "..") for part in value.split("/"))
          and re.fullmatch(r"[A-Za-z0-9._~/-]+", value.replace(PLACEHOLDER, "x")))
    if not ok:
        raise ValueError(f"params.{what} must be a file's path beside the manifest with {PLACEHOLDER} once in it, "
                         f"e.g. 'images/{PLACEHOLDER}.tif' (letters, digits and ._~-/ only, no '..'), got {value!r}")
    return str(value)


def _dtype(value: object) -> np.dtype | None:
    if value is None:
        return None
    try:
        dtype = np.dtype(value) if isinstance(value, str) else None
    except TypeError:
        dtype = None
    if dtype is None or dtype.kind not in "iu":
        raise ValueError(f"params.dtype must name a whole-number dtype, e.g. 'uint16', got {value!r}")
    return dtype


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    column = p.get("column")
    if not isinstance(column, str) or not column:
        raise ValueError(f"params.column must be the name of the CSV column that holds the file names, got {column!r}")
    files = _template(p.get("files"), "files")
    measured = _template(p["sizes"], "sizes") if p.get("sizes") is not None else files
    size = p.get("size")
    if size is not None and size != "canvas":
        size = _box(size, "size, when it is not 'canvas',")
    within = _box(p["within"], "within") if p.get("within") is not None else None
    larger_than = _box(p["larger_than"], "larger_than") if p.get("larger_than") is not None else None
    count, dtype = p.get("count"), _dtype(p.get("dtype"))
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")

    names = _names(_rows(io.fetch(url).read_text(encoding="utf-8-sig"), url), url, column, _where(p.get("where")))
    folder = url[:url.rindex("/") + 1]

    def at(template: str, name: str) -> str:
        return folder + template.replace(PLACEHOLDER, _quote(name))

    headers = _together(lambda u: _use(io, u, lambda tif: _header(tif, u), BLOCK), [at(measured, n) for n in names])
    sizes = [(h, w) for h, w, _ in headers]
    chosen = _choose(sizes, url, size, within, larger_than)
    if count is not None and len(chosen) != count:
        raise ValueError(f"{url}: {len(chosen)} files are selected, not params.count {count}: the manifest or the "
                         f"files changed, or the binding is wrong. The files of the selected rows measure "
                         f"{_offered(sizes)}")
    if measured == files:       # every file's header was read: what `read` would refuse is known now
        dtypes = Counter(str(headers[i][2]) for i in chosen)
        odd = [names[i] for i in chosen if headers[i][2].kind not in "iub"]
        if dtype is None and len(dtypes) > 1:
            rare = min(dtypes, key=lambda d: dtypes[d])
            example = next(names[i] for i in chosen if str(headers[i][2]) == rare)
            raise ValueError(f"{url}: the files differ in dtype: {dict(dtypes)} (files per dtype; {example!r} is "
                             f"{rare}). An array has one dtype: give params.dtype, e.g. 'uint16', to read "
                             "whole-number files as that dtype (a value that does not fit it raises)")
        if dtype is not None and odd:
            raise ValueError(f"{url}: params.dtype converts whole numbers only, and {len(odd)} files are not, "
                             f"e.g. {odd[0]!r} ({dict(dtypes)})")
    picked = [sizes[i] for i in chosen]
    plane = (max(h for h, _ in picked), max(w for _, w in picked))
    return _Planes(io, [at(files, names[i]) for i in chosen], picked, plane, dtype)
