"""The two kinds of annotation a deposit keeps beside its images, one file per image, as one label each.

Masks: single-page grey TIFFs that are not of one sample type. One file is a 1-bit (bilevel) page with the
samples 0/1, the next an 8-bit page with 0/255, as one program and then another wrote them. Each file is read
whole and checked: it may hold 0 and one other value, and the label is 1 where the stored sample is not 0
(uint8, zyx, one file per z). A file with more values holds ids or greys and raises with them.

Points: headerless text files of one point per line, two numbers separated by spaces or tabs, which may have a
fraction (centroids):

    44.728 58.222
    100.83 8.2313

The files state neither the grid (`shape`), nor which number is x (`columns`), nor the coordinate of the centre
of the top-left pixel (`origin`); the binding does. A point is in the pixel whose centre is nearest. The label
is uint16: 0 where no point is, a point's 1-based line number at its pixel.

Which of the two the urls are is read from the first file's first bytes. See README.md."""
import math
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-mixed-depth-masks-fractional-txt-points-i1520"
COUNTER = re.compile(r"\d+(?=\D*$)")        # the last run of digits of a file name
TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
MAX_TEXT = 4 << 20                          # bytes of the longest table read (the example's are about 1 kB)
MAX_POINTS = int(np.iinfo(np.uint16).max)
NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
POINT = re.compile(rf"({NUMBER})[ \t]+({NUMBER})")
COLUMNS = ("xy", "yx")
ORIGINS = (0, 0.5, 1)
POINT_PARAMS = ("shape", "columns", "origin")
SHOWN = 8                                   # values or names listed in an error


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:      # a deflated zip member, or a server without Range: the whole file is staged
        return io.fetch(url).open("rb")


def _select(n: int, sel: int | slice) -> np.ndarray:
    """The indices of an axis of length n that a region asks for (0-d for a single index)."""
    return np.arange(n)[sel]


# ---------------------------------------------------------------------------------------------- masks

def _kind(page: tifffile.TiffPage) -> str:
    return f"{'1-bit' if page.dtype == np.bool_ else page.dtype} {tuple(page.shape)}"


class _Masks:
    """One single-page grey TIFF per z plane, of 1-bit or unsigned whole-number samples that may differ from
    file to file, as 0/1."""

    def __init__(self, io: IO, urls: list[str]):
        self._io, self._urls = io, urls
        with tifffile.TiffFile(self._file(0)) as tif:
            self._page_shape = tuple(int(n) for n in self._page(tif, 0).shape)
        ny, nx = self._page_shape
        self.shape: tuple[int, ...] = (len(urls), ny, nx) if len(urls) > 1 else (ny, nx)
        self.axes = "zyx" if len(urls) > 1 else "yx"
        self.dtype = np.dtype(np.uint8)
        self.voxel_size_nm = None       # a plain TIFF's resolution tags are a print size (72 dpi), not the pixels'
        self.access = "plane"           # a file is decoded whole: every sample of it is checked
        self.values: dict[int, tuple[int, ...]] = {}    # plane -> the stored values of its file, once read
        self._last: tuple[int, np.ndarray] | None = None

    def _file(self, k: int) -> BinaryIO:
        fh = _open(self._io, self._urls[k])
        if fh.read(4) not in TIFF_MAGIC:
            fh.close()
            raise ValueError(f"{_name(self._urls[k])} (url {k + 1} of {len(self._urls)}) is not a TIFF, as the "
                             "first url is: the urls of one array are all masks or all point tables")
        fh.seek(0)
        return fh

    def _page(self, tif: tifffile.TiffFile, k: int) -> tifffile.TiffPage:
        name = _name(self._urls[k])
        series = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or series.axes != "YX":
            raise ValueError(f"{name}: {len(tif.pages)} page(s), tifffile axes {series.axes!r} "
                             f"{tuple(series.shape)}; this snippet reads one single-page grey (YX) mask per file")
        page = tif.pages[0]
        photometric = getattr(page.photometric, "name", str(page.photometric))
        if page.dtype is None or not (page.dtype == np.bool_ or np.dtype(page.dtype).kind == "u"):
            raise ValueError(f"{name}: samples of type {page.dtype} ({page.bitspersample} bits); this snippet "
                             "reads masks of 1-bit or unsigned whole-number samples (uint8, uint16)")
        if photometric != "MINISBLACK":
            raise ValueError(f"{name}: photometric {photometric}; this snippet reads grey masks whose 0 is black "
                             "(MINISBLACK), where a sample that is not 0 is the mask. In a MINISWHITE file 0 is "
                             "white and in a PALETTE file a sample is an index into colours, so which samples "
                             "are the mask is not what the samples say")
        if k > 0 and tuple(page.shape) != self._page_shape:
            raise ValueError(f"{name}: {_kind(page)} differs in size from the first file's {self._page_shape} "
                             f"({_name(self._urls[0])}); the files of one array may differ in sample type, "
                             "never in height or width")
        return page

    def _plane(self, k: int) -> np.ndarray:
        """Plane k as 0/1: the whole page, decoded and checked once (the last one read is kept)."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        name = _name(self._urls[k])
        with tifffile.TiffFile(self._file(k)) as tif:
            page = self._page(tif, k)
            kind = _kind(page)
            stored = np.asarray(page.asarray())
        if stored.shape != self._page_shape:
            raise ValueError(f"{name}: decoded as {stored.shape}, its header says {self._page_shape}")
        values = np.unique(stored)
        if values.size > 2 or (values.size == 2 and values[0] != 0):
            shown = ", ".join(str(int(v)) for v in values[:SHOWN]) + (", ..." if values.size > SHOWN else "")
            raise ValueError(
                f"{name}: {kind} holds {values.size} values ({shown}); a binary mask holds 0 and one other value "
                "(0/1 in a 1-bit file, 0/255 or 0/1 in an 8-bit one). "
                + ("More than two values are ids or greys: read them with a reader that returns stored values"
                   if values.size > 2 else "Without a 0 the file does not say which of its two values is the mask"))
        self.values[k] = tuple(int(v) for v in values)
        plane = (stored != 0).astype(np.uint8)
        self._last = (k, plane)
        return plane

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        if self.axes == "yx":
            return np.array(self._plane(0)[y, x])       # a copy: the plane is kept for the next read
        zs = _select(self.shape[0], region.get("z", slice(None)))
        if zs.ndim == 0:
            return np.array(self._plane(int(zs))[y, x])
        if not zs.size:
            return np.zeros((0,) + self._page_shape, np.uint8)[:, y, x]
        return np.stack([self._plane(int(k))[y, x] for k in zs])


# --------------------------------------------------------------------------------------------- points

class _Points:
    """One table per z plane on a (ny, nx) grid: 0 where no point is, else the point's 1-based line number."""

    def __init__(self, io: IO, urls: list[str], shape: tuple[int, ...], columns: str, origin: float):
        self._io, self._urls, self._columns, self._origin = io, urls, columns, origin
        self.axes, self.shape = "zyx"[3 - len(shape):], shape
        self.dtype, self.access, self.voxel_size_nm = np.dtype(np.uint16), "plane", None
        self._tables: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}    # plane -> rows, columns, ids

    def table(self, k: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points of plane k that the label holds: pixel rows, pixel columns and ids (1-based numbers among
        the table's points). Read once. A point outside the grid raises; of several points in one pixel the
        first is kept."""
        if k not in self._tables:
            name = _name(self._urls[k])
            text = _text(self._io, self._urls[k])
            first, second, lines = _parse(text, name)
            ny, nx = self.shape[-2:]
            rows, cols = _pixels(first, second, self._columns, self._origin)
            outside = np.flatnonzero((rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx))
            if outside.size:
                i = int(outside[0])
                raise ValueError(
                    f"{name}: {outside.size} of its {rows.size} points are outside the grid {nx} wide and {ny} "
                    f"high (params.shape) with columns {self._columns!r} and origin {self._origin:g}; the first "
                    f"is line {int(lines[i])}, {text.splitlines()[int(lines[i]) - 1].strip()[:60]!r}. "
                    f"{_offers(first, second)}. {_fits(first, second, ny, nx)}")
            _, kept = np.unique(rows * nx + cols, return_index=True)       # the first point of each pixel
            kept.sort()
            self._tables[k] = rows[kept], cols[kept], (kept + 1).astype(np.uint16)
        return self._tables[k]

    def _plane(self, k: int, ys: int | slice, xs: int | slice) -> np.ndarray:
        """The region (ys, xs) of plane k: only the points inside it are placed."""
        ny, nx = self.shape[-2:]
        rows, cols, ids = self.table(k)
        at_y, shape_y = _positions(ny, ys)
        at_x, shape_x = _positions(nx, xs)
        out = np.zeros((int(at_y.max()) + 1, int(at_x.max()) + 1), np.uint16)
        py, px = at_y[rows], at_x[cols]
        inside = (py >= 0) & (px >= 0)
        out[py[inside], px[inside]] = ids[inside]
        return out.reshape(shape_y + shape_x)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        if self.axes == "yx":
            return self._plane(0, ys, xs)
        zs = _select(self.shape[0], region.get("z", slice(None)))
        if zs.ndim == 0:
            return self._plane(int(zs), ys, xs)
        if not zs.size:
            return np.zeros((0,) + _positions(self.shape[1], ys)[1] + _positions(self.shape[2], xs)[1], np.uint16)
        return np.stack([self._plane(int(k), ys, xs) for k in zs])


def _positions(n: int, sel: int | slice) -> tuple[np.ndarray, tuple[int, ...]]:
    """For an axis of length n and what a region asks of it: per index of the axis its place in the result (-1:
    not asked for), and the result's shape along the axis (() for a single index)."""
    asked = _select(n, sel)
    at = np.full(n, -1, np.int64)
    at[asked] = np.arange(asked.size).reshape(asked.shape)
    return at, asked.shape


def _pixels(first: np.ndarray, second: np.ndarray, columns: str, origin: float) -> tuple[np.ndarray, np.ndarray]:
    """Pixel rows and columns (from 0) of the points whose two numbers are `first` and `second`: the pixel whose
    centre is nearest, where the centre of pixel i is at i + origin. A point halfway between two centres (on the
    edge two pixels share) goes to the higher one."""
    x, y = (first, second) if columns == "xy" else (second, first)
    return (np.floor(y - origin + 0.5).astype(np.int64), np.floor(x - origin + 0.5).astype(np.int64))


def _offers(first: np.ndarray, second: np.ndarray) -> str:
    """What a table says about itself: the range of each of its two numbers."""
    if not first.size:
        return "The file has no points"
    return (f"The file's first numbers run from {first.min():g} to {first.max():g} and its second numbers "
            f"from {second.min():g} to {second.max():g}")


def _fits(first: np.ndarray, second: np.ndarray, ny: int, nx: int) -> str:
    """Which choices of columns and origin put every point of a table on a (ny, nx) grid."""
    fit = []
    for columns in COLUMNS:
        for origin in ORIGINS:
            rows, cols = _pixels(first, second, columns, origin)
            if ((rows >= 0) & (rows < ny) & (cols >= 0) & (cols < nx)).all():
                fit.append(f"columns {columns!r} with origin {origin:g}")
    if not fit:
        return ("No choice of params.columns and params.origin puts every point on this grid: the points were "
                "not marked on it, or params.shape is not the image's height and width")
    return f"Every point of this file is on the grid with {', or '.join(fit)}; the other files may narrow that"


def _text(io: IO, url: str) -> str:
    """The whole text of one table."""
    name = _name(url)
    with _open(io, url) as fh:
        if (n := fh.seek(0, 2)) > MAX_TEXT:
            raise ValueError(f"{name}: {n} bytes; a point table is one short line per point and this snippet "
                             f"reads at most {MAX_TEXT} bytes of one")
        fh.seek(0)
        b = fh.read()
    if b[:4] in TIFF_MAGIC:
        raise ValueError(f"{name} is a TIFF, and the first url is a text file: the urls of one array are all "
                         "masks or all point tables")
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name}: neither a TIFF nor a text file (starts with {b[:16]!r}); each url is one mask "
                         "(a single-page grey TIFF) or one point table (a text of two numbers per line)") from None


def _parse(text: str, name: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The first and the second number of every point, in file order, and the number of the line each is on.
    Blank lines are skipped; any other line that is not two numbers raises."""
    first, second, lines = [], [], []
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        m = POINT.fullmatch(s)
        if m is None or not (math.isfinite(float(m[1])) and math.isfinite(float(m[2]))):
            raise ValueError(
                f"{name}: line {i} is {s[:60]!r}, not two numbers separated by spaces or tabs. This snippet reads "
                "headerless tables of positions only (whole numbers or with a fraction, such as '44.728 58.222'): "
                "a header line, other separators and further columns are not read")
        first.append(float(m[1]))
        second.append(float(m[2]))
        lines.append(i)
    if len(first) > MAX_POINTS:
        raise ValueError(f"{name}: {len(first)} points do not fit the label's uint16 ids (at most {MAX_POINTS})")
    return np.array(first, np.float64), np.array(second, np.float64), np.array(lines, np.int64)


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _look(io: IO, urls: list[str]) -> str:
    """What the first table offers, for the error of a param that is missing or wrong."""
    name = _name(urls[0])
    text = _text(io, urls[0])
    first, second, _ = _parse(text, name)
    start = ", ".join(repr(s.strip()) for s in [s for s in text.splitlines() if s.strip()][:3])
    whole = bool(first.size) and bool((first == np.floor(first)).all() and (second == np.floor(second)).all())
    return (f"The first of the {len(urls)} files, {name}, has {first.size} points"
            + (f" and starts with the lines {start}. {_offers(first, second)}; "
               f"{'all are whole numbers' if whole else 'they have fractions'}" if first.size else ""))


def _open_points(io: IO, urls: list[str], params: dict) -> Array:
    shape, columns, origin = (params.get(k) for k in POINT_PARAMS)
    wrong = []
    if not (isinstance(shape, (list, tuple)) and len(shape) in (2, 3) and all(_whole(n) and n > 0 for n in shape)):
        wrong.append(f"params.shape must be the shape of the raw the label pairs with, without its channels: "
                     f"[images, height, width] with one file per image ({len(urls)} here), or [height, width] for "
                     f"one file and a raw without z; got {shape!r}. The files do not state it; the height and "
                     "width are above the largest y and x of every file")
    if columns not in COLUMNS:
        wrong.append(f"params.columns must be 'xy' (a line is the point's x, then its y: column, then row of the "
                     f"image) or 'yx' (row, then column); got {columns!r}. The files do not say which")
    if isinstance(origin, bool) or not isinstance(origin, (int, float)) or origin not in ORIGINS:
        wrong.append(f"params.origin must be the coordinate of the centre of the top-left pixel: 0 (pixel indices "
                     f"from 0), 1 (the first row and column are 1, as MATLAB counts) or 0.5 (the top-left pixel "
                     f"spans 0 to 1, as ImageJ measures); got {origin!r}. The files do not say which")
    if wrong:
        raise ValueError("The urls are point tables (text). " + "; ".join(wrong) + ". " + _look(io, urls))
    shape = tuple(int(n) for n in shape)
    images = shape[0] if len(shape) == 3 else 1
    if images != len(urls):
        raise ValueError(f"params.shape {list(shape)} is {images} image(s){'' if len(shape) == 3 else ' (no z)'}, "
                         f"the urls name {len(urls)} file(s) ({_name(urls[0])} ... {_name(urls[-1])}): one file is "
                         "one z plane, so shape is [images, height, width] with as many images as files")
    return _Points(io, urls, shape, columns, float(origin))


# ----------------------------------------------------------------------------------------------- urls

def _numbered(url: str, last: int) -> list[str]:
    """`url` and its successors up to counter `last`: the last digit run of the file name, same zero padding."""
    m = COUNTER.search(url, url.rfind("/") + 1)
    if "::" in url[url.find("://") + 3:] or m is None:
        raise ValueError(f"params.last needs a plain file url whose name holds a number, got {url!r}")
    first, width = int(m.group()), len(m.group())
    if last < first:
        raise ValueError(f"params.last {last} is below the first file's number {first} ({_name(url)})")
    padded = m.group().startswith("0")
    if padded and len(str(last)) > width:
        raise ValueError(f"params.last {last} does not fit the zero-padded width {width} of {_name(url)}")
    return [f"{url[:m.start()]}{n:0{width if padded else 0}d}{url[m.end():]}" for n in range(first, last + 1)]


def _files(src: Source, io: IO) -> list[str]:
    last = src.params.get("last")
    if last is not None:
        if not _whole(last):
            raise ValueError(f"params.last must be the whole number in the last file's name, got {last!r}")
        if len(src.urls) != 1:
            raise ValueError(f"params.last counts up from one url (the first file), got {len(src.urls)} urls; "
                             "without it the urls are the files, in order")
        urls = _numbered(src.urls[0], last)
    else:
        urls = [u for url in src.urls for u in io.expand(url)]
    if not urls:
        raise ValueError(f"{NAME} needs at least one url: the masks or the point tables, one file per image")
    twice = sorted({u for u in urls if urls.count(u) > 1})
    if twice:
        raise ValueError(f"urls name {len(twice)} file(s) twice, e.g. {_name(twice[0])}: each file is one z plane")
    return urls


def open_array(src: Source, io: IO) -> Array:
    urls = _files(src, io)
    with _open(io, urls[0]) as fh:
        magic = fh.read(4)
    if magic not in TIFF_MAGIC:
        return _open_points(io, urls, src.params)
    given = [k for k in POINT_PARAMS if src.params.get(k) is not None]
    if given:
        raise ValueError(f"{_name(urls[0])} is a TIFF: the urls are masks, which take no "
                         f"{', '.join('params.' + k for k in given)} (they place point tables, text files, on a "
                         "grid; a mask's grid is its own)")
    return _Masks(io, urls)
