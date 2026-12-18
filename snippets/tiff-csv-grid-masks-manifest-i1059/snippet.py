"""Single-page grey TIFF images and their masks stored as CSV pixel grids, named by the rows of a CSV manifest,
one file per z plane (`zyx`), where the files differ in height and width.

A CSV pixel grid is a text file with no header: one line per image row, one whole number per pixel, separated by
commas (`0,0,1,1` ...), lines ending in LF or CRLF. Its height is its number of lines and its width the number of
values in a line. It is read as an integer array, the values as stored.

The one url is the manifest, a CSV table with a header line. `params.column` is the column that holds a file name
per row and `params.pattern` what such a name looks like, with `{id}` where the names differ
(`test_image_{id}.tiff`). `params.files` is the path, beside the manifest, of the file this array reads for an id
(`Image/test_image_{id}.tiff` for the raw, `Mask/test_mask_{id}.csv` for its label), so no directory listing is
needed. The rows are ordered by name.

`open_array` measures: it takes the height and width of one file per row (`params.sizes`, by default `files`; a
raw and its label name the same files, the grids) and `params.size` [height, width] makes the array the rows of
that size, each plane its file and nothing added. `params.exclude` leaves rows out by id: those whose image and
grid turn out not to have one size, which a read refuses. A TIFF is measured by its header and a grid by its line ends
and the commas of its first line: no value is decoded at open.

`read` decodes the rows it is asked for. A file of at most 8 MiB is staged whole (one request, and it stays in the
dataset cache); a longer TIFF is read by range.
"""
import csv
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
PLACEHOLDER = "{id}"
PIECE = 8 << 20      # a file up to this long is one request when staged whole: it is not read by range
PARALLEL = 4         # files measured at once
SHOWN = 5            # names that an error shows
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
LINE = re.compile(rb"[ \t]*[+-]?[0-9]+[ \t]*(?:,[ \t]*[+-]?[0-9]+[ \t]*)*")
T = TypeVar("T")

_MEASURED: dict[str, tuple[int, int]] = {}   # file url -> (height, width): a file is measured once in a process


def _quote(text: str) -> str:
    """`text` as part of one segment of a url path: every character but letters, digits and ._~- percent-encoded."""
    return "".join(c if c in UNRESERVED else "".join(f"%{b:02X}" for b in c.encode("utf-8")) for c in text)


def _rows(data: bytes, url: str) -> list[dict[str, str]]:
    """The manifest's rows by column name; a row with more or fewer cells than the header raises."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:      # a table saved in a one-byte encoding (a dash in a citation): the names are ASCII
        text = data.decode("latin-1")
    reader = csv.reader(text.splitlines(keepends=True), strict=True)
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


def _ids(rows: list[dict[str, str]], url: str, column: object, pattern: object) -> list[str]:
    """The ids of the manifest's rows, in the order of their names: what stands for {id} in each name."""
    known = list(rows[0]) if rows else []
    if not isinstance(column, str) or column not in known:
        raise ValueError(f"{url}: params.column must be the column that holds the file names, got {column!r}; the "
                         f"manifest's columns are {known}")
    names = sorted(row[column] for row in rows)
    shown = ", ".join(repr(n) for n in names[:SHOWN])
    if not isinstance(pattern, str) or pattern.count(PLACEHOLDER) != 1:
        raise ValueError(f"{url}: params.pattern must be what a name in column {column!r} looks like, with "
                         f"{PLACEHOLDER} once where the names differ, got {pattern!r}; the column's {len(names)} "
                         f"names start {shown}")
    head, tail = pattern.split(PLACEHOLDER)
    odd = [n for n in names if not (n.startswith(head) and n.endswith(tail) and len(n) > len(head) + len(tail))]
    if odd:
        raise ValueError(f"{url}: {len(odd)} of the {len(names)} names in column {column!r} are not params.pattern "
                         f"{pattern!r}, e.g. {odd[0]!r}; the names start {shown}")
    ids = [n[len(head):len(n) - len(tail)] for n in names]
    for i in ids:
        if any(c in "/\\" or ord(c) < 32 or ord(c) == 127 for c in i):
            raise ValueError(f"{url}: column {column!r} holds a name with a slash or a control character in it "
                             f"({i!r} for {PLACEHOLDER})")
    if len(set(ids)) != len(ids):
        twice = sorted(i for i, k in Counter(ids).items() if k > 1)
        raise ValueError(f"{url}: column {column!r} names {len(twice)} files twice, e.g. {pattern.replace(PLACEHOLDER, twice[0])!r}")
    if not ids:
        raise ValueError(f"{url}: the manifest has no rows")
    return ids


def _use(io: IO, url: str, work: Callable[[BinaryIO, bool], T]) -> T:
    """`work` on the file at `url` and whether it is read by range: it is staged whole (into the dataset cache)
    when it is at most PIECE long or its host serves no ranges."""
    try:
        fh = io.open(url)
        try:
            if fh.seek(0, 2) > PIECE:
                fh.seek(0)
                return work(fh, True)
        finally:
            fh.close()
    except NeedsFetch:
        pass
    with open(io.fetch(url), "rb") as fh:
        return work(fh, False)


def _is_tiff(fh: BinaryIO) -> bool:
    fh.seek(0)
    return fh.read(4) in TIFF_MAGIC


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The file's one page: grey, in strips. Anything else raises and says what the file is."""
    s, page = tif.series[0], tif.pages[0]
    if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX" or page.is_tiled or page.dtype is None:
        raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series and "
                         f"{len(tif.pages)} pages, {'tiles' if page.is_tiled else 'strips'}, dtype {page.dtype}; "
                         "this snippet reads single-page grey (YX) TIFF files stored in strips only")
    return page


def _plain(page: tifffile.TiffPage) -> bool:
    """Whether the strips hold the samples as they are, so that single rows can be asked for."""
    return (page.compression == 1 and page.predictor == 1 and page.fillorder == 1
            and page.bitspersample == page.dtype.itemsize * 8)


def _lines(data: bytes, url: str) -> list[bytes]:
    """The lines of a CSV grid, one per image row; empty lines after the last row are not rows."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    lines = data.split(b"\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or b"\x00" in data[:4096]:
        raise ValueError(f"{url}: {len(data)} bytes that are neither a TIFF nor lines of text; this snippet reads "
                         "TIFF files and CSV pixel grids (a line per image row, a whole number per pixel)")
    return lines


def _grid_rows(lines: list[bytes], lo: int, hi: int, width: int, dtype: np.dtype, url: str) -> np.ndarray:
    """Rows [lo, hi) of a CSV grid as numbers: every line must hold `width` whole numbers that fit `dtype`."""
    out = np.empty((hi - lo, width), dtype)
    limits = np.iinfo(dtype)
    for r in range(lo, hi):
        line = lines[r].rstrip(b"\r")
        raw = np.frombuffer(line, np.uint8)
        if len(line) == 2 * width - 1 and (raw[1::2] == 44).all() and ((digits := raw[0::2] - 48) <= 9).all():
            out[r - lo] = digits            # one digit per pixel, as the masks are written: no text is parsed
            continue
        if not LINE.fullmatch(line):
            bad = next((f for f in line.split(b",") if not LINE.fullmatch(f)), line)
            raise ValueError(f"{url}: line {r + 1} holds {bad[:40]!r} where a whole number is expected; this snippet "
                             "reads CSV grids of whole numbers separated by commas")
        values = [int(f) for f in line.split(b",")]
        if len(values) != width:
            raise ValueError(f"{url}: line {r + 1} has {len(values)} values, line 1 has {width}: not a pixel grid")
        if min(values) < limits.min or max(values) > limits.max:
            raise ValueError(f"{url}: line {r + 1} holds values from {min(values)} to {max(values)}, which do not "
                             f"fit the array's dtype {dtype}; give params.dtype a whole-number dtype that holds them")
        out[r - lo] = values
    return out


def _measure(io: IO, url: str) -> tuple[int, int]:
    """Height and width of the file at `url`: a TIFF's from its header, a CSV grid's from its lines."""
    if url not in _MEASURED:
        def size(fh: BinaryIO, _: bool) -> tuple[int, int]:
            if _is_tiff(fh):
                fh.seek(0)
                with tifffile.TiffFile(fh) as tif:
                    page = _page(tif, url)
                    return int(page.imagelength), int(page.imagewidth)
            fh.seek(0)
            lines = _lines(fh.read(), url)
            return len(lines), lines[0].count(b",") + 1

        _MEASURED[url] = _use(io, url, size)
    return _MEASURED[url]


def _offered(sizes: list[tuple[int, int]]) -> str:
    """Every measured size with its file count, for an error: `128x128 (2), 512x1024 (6)`."""
    counts = sorted(Counter(sizes).items())
    return (", ".join(f"{h}x{w} ({n})" for (h, w), n in counts)
            + f"; {len(counts)} sizes (height x width) in {len(sizes)} files")


class _Planes:
    axes = "zyx"
    voxel_size_nm = None        # neither the manifest nor a grid has one; these TIFFs carry no resolution tags

    def __init__(self, io: IO, urls: list[str], ids: list[str], size: tuple[int, int], dtype: np.dtype | None):
        self._io, self._urls, self._ids, self._size = io, urls, ids, size
        self.shape = (len(urls), *size)
        self._grid, found, in_pieces, ranged = _use(io, urls[0], lambda fh, ranged: self._first(fh, urls[0], ranged))
        if self._grid:
            self.dtype = dtype if dtype is not None else np.dtype(np.uint8)
        elif dtype is not None:
            raise ValueError(f"{urls[0]}: a TIFF, whose dtype is its own ({found}); params.dtype is for an array of "
                             "CSV grids")
        else:
            self.dtype = found
        # the first file's: a region costs its file when that is staged whole, is a grid or is one compressed
        # strip, and the rows that hold it when a long TIFF is read by range
        self.access = "chunk" if in_pieces and ranged else "plane"

    def _first(self, fh: BinaryIO, url: str, ranged: bool) -> tuple[bool, np.dtype | None, bool, bool]:
        """Of the array's first file: whether it is a CSV grid, a TIFF's dtype, and whether its rows come apart
        and are read by range."""
        if not _is_tiff(fh):
            return True, None, False, False
        fh.seek(0)
        with tifffile.TiffFile(fh) as tif:
            page = _page(tif, url)
            self._same(0, int(page.imagelength), int(page.imagewidth))
            return False, np.dtype(page.dtype).newbyteorder("="), _plain(page) or len(page.dataoffsets) > 1, ranged

    def _same(self, k: int, height: int, width: int) -> None:
        if (height, width) != self._size:
            raise ValueError(f"{self._urls[k]}: the file is {height}x{width} (height x width), but the file measured "
                             f"for its row (params.sizes) is {self._size[0]}x{self._size[1]}: the two are not on one "
                             f"grid. Such a row is left out with params.exclude: [{self._ids[k]!r}] on the raw and "
                             "on its label")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._part(range(len(self._urls))[sel], ysel, xsel)   # IndexError when out of range, like numpy
        parts = [self._part(k, ysel, xsel) for k in range(len(self._urls))[sel]]
        if not parts:
            return np.empty((0, *np.empty(self._size, bool)[ysel][..., xsel].shape), self.dtype)
        return np.stack(parts)

    def _part(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """Plane k at (ysel, xsel): the rows that hold it are decoded, then cut."""
        ys = np.arange(self._size[0])[ysel]
        if ys.size == 0:
            return np.empty(self._size, self.dtype)[ysel][..., xsel]
        lo, hi = int(ys.min()), int(ys.max()) + 1
        url = self._urls[k]
        rows = _use(self._io, url, lambda fh, _: self._file_rows(fh, k, lo, hi))
        return rows[ys - lo][..., xsel]

    def _file_rows(self, fh: BinaryIO, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows [lo, hi) of file k, which must be what the array's first file is and of its size."""
        url = self._urls[k]
        if _is_tiff(fh) == self._grid:
            raise ValueError(f"{url}: {'a TIFF' if self._grid else 'not a TIFF'}, while the array's first file "
                             f"{self._urls[0]} is {'a CSV grid' if self._grid else 'a TIFF'}")
        fh.seek(0)
        if self._grid:
            lines = _lines(fh.read(), url)
            self._same(k, len(lines), lines[0].count(b",") + 1)
            return _grid_rows(lines, lo, hi, self._size[1], self.dtype, url)
        with tifffile.TiffFile(fh) as tif:
            page = _page(tif, url)
            h, w = int(page.imagelength), int(page.imagewidth)
            self._same(k, h, w)
            if np.dtype(page.dtype).newbyteorder("=") != self.dtype:
                raise ValueError(f"{url}: dtype {page.dtype}, the array's first file {self._urls[0]} has {self.dtype}")
            per = min(int(page.rowsperstrip), h)
            if len(page.dataoffsets) != -(-h // per) or len(page.databytecounts) != len(page.dataoffsets):
                raise ValueError(f"{url}: {len(page.dataoffsets)} strips of {per} rows do not make {h} rows")
            parts = []
            for s in range(lo // per, (hi - 1) // per + 1):
                top, a, b = s * per, max(lo, s * per), min(hi, s * per + per)
                parts.append(self._strip(tif, page, url, s, min(per, h - top), w, a - top, b - top))
            rows = np.concatenate(parts)
            return rows.astype(self.dtype, copy=False)      # a big-endian file's samples in this machine's order

    @staticmethod
    def _strip(tif: tifffile.TiffFile, page: tifffile.TiffPage, url: str, s: int, rows: int, w: int,
               a: int, b: int) -> np.ndarray:
        """Rows [a, b) of strip s, which holds `rows` rows: their bytes alone when the strip is plain, else cut
        from the decoded strip."""
        offset, count = int(page.dataoffsets[s]), int(page.databytecounts[s])
        fh = tif.filehandle
        if _plain(page):
            item = page.dtype.itemsize
            if count < rows * w * item:
                raise ValueError(f"{url}: strip {s} is {count} bytes, {rows} rows of {w} need {rows * w * item}")
            fh.seek(offset + a * w * item)
            data = fh.read((b - a) * w * item)
            if len(data) != (b - a) * w * item:
                raise ValueError(f"{url}: strip {s} ends early")
            return np.frombuffer(data, np.dtype(page.dtype).newbyteorder(tif.byteorder)).reshape(b - a, w)
        fh.seek(offset)
        decoded = page.decode(fh.read(count), s)[0] if count else None
        if decoded is None:     # an empty segment: tifffile reads it as 0
            decoded = np.zeros((rows, w), page.dtype)
        if decoded.size != rows * w:
            raise ValueError(f"{url}: strip {s} decodes to {decoded.size} samples, not {rows} rows of {w}")
        return decoded.reshape(rows, w)[a:b]


def _template(value: object, what: str) -> str:
    """A path below the manifest's folder with one {id} in it."""
    ok = (isinstance(value, str) and value.count(PLACEHOLDER) == 1 and not value.startswith("/")
          and not any(part in ("", ".", "..") for part in value.split("/"))
          and re.fullmatch(r"[A-Za-z0-9._~/-]+", value.replace(PLACEHOLDER, "x")))
    if not ok:
        raise ValueError(f"params.{what} must be a file's path beside the manifest with {PLACEHOLDER} once in it, "
                         f"e.g. 'Mask/test_mask_{PLACEHOLDER}.csv' (letters, digits and ._~-/ only, no '..'), got "
                         f"{value!r}")
    return str(value)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    files = _template(p.get("files"), "files")
    measured = _template(p["sizes"], "sizes") if p.get("sizes") is not None else files
    size, count, dtype = p.get("size"), p.get("count"), None
    if size is not None and not (isinstance(size, list) and len(size) == 2 and all(_whole(v) for v in size)):
        raise ValueError(f"params.size must be [height, width], two positive whole numbers, got {size!r}")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if p.get("dtype") is not None:
        try:
            dtype = np.dtype(p["dtype"]) if isinstance(p["dtype"], str) else None
        except TypeError:
            dtype = None
        if dtype is None or dtype.kind not in "iu":
            raise ValueError(f"params.dtype must name a whole-number dtype, e.g. 'uint16', got {p['dtype']!r}")

    exclude = p.get("exclude")
    if exclude is not None and not (isinstance(exclude, list) and exclude and all(isinstance(e, str) for e in exclude)):
        raise ValueError(f"params.exclude must be a list of ids as text (quote numbers: ['0248']), got {exclude!r}")

    ids = _ids(_rows(io.fetch(url).read_bytes(), url), url, p.get("column"), p.get("pattern"))
    if exclude:
        if absent := [e for e in exclude if e not in ids]:
            raise ValueError(f"{url}: params.exclude names {absent[:SHOWN]}, which are not ids of the manifest; its "
                             f"{len(ids)} ids start {ids[:SHOWN]}")
        ids = [i for i in ids if i not in exclude]
        if not ids:
            raise ValueError(f"{url}: params.exclude leaves no row")
    folder = url[:url.rindex("/") + 1]

    def at(template: str, i: str) -> str:
        return folder + template.replace(PLACEHOLDER, _quote(i))

    with ThreadPoolExecutor(PARALLEL) as pool:
        sizes = list(pool.map(lambda i: _measure(io, at(measured, i)), ids))
    if size is None and len(set(sizes)) > 1:
        raise ValueError(f"{url}: the files differ in size, and an array has one shape. Give params.size: [height, "
                         f"width] for the files of one size as they are, one array per size. They measure "
                         f"{_offered(sizes)}")
    wanted = sizes[0] if size is None else (size[0], size[1])
    chosen = [i for i, hw in zip(ids, sizes) if hw == wanted]
    if not chosen:
        raise ValueError(f"{url}: no file measures params.size {wanted[0]}x{wanted[1]} (height x width); the files "
                         f"measure {_offered(sizes)}")
    if count is not None and len(chosen) != count:
        raise ValueError(f"{url}: {len(chosen)} files measure {wanted[0]}x{wanted[1]}, not params.count {count}: "
                         f"the manifest or the files changed, or the binding is wrong. The files measure "
                         f"{_offered(sizes)}")
    return _Planes(io, [at(files, i) for i in chosen], chosen, wanted, dtype)
