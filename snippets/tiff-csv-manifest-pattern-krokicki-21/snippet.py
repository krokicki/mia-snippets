"""Single-page grey TIFF files named by the rows of a CSV manifest and chosen by name pattern, one file per z plane
(`zyx`).

The one url is the manifest. `params.column` is the CSV column that holds each file's name, `params.pattern` the
fnmatch pattern(s) a row's name must match (`*_DAPI.tif`) and `params.exclude` the pattern(s) it must not. The
selected rows are ordered by name. With `partner: [old, new]` every selected row has a partner, the row whose name
has `old` replaced by `new` (`_DAPI.tif` -> `_MASK.tif`); `read: partner` makes the array read the partners
instead of the rows. A raw and its label give the same `pattern`, `exclude` and `partner`, the label adds `read:
partner`, and so both hold the same rows in the same order.

An array has one shape and the files differ in height and width, so every plane is a canvas (height, width): a
file's pixels sit unchanged at the top left of its plane, pixel (y, x) of the file at (y, x) of the plane, and the
rest of the plane is 0. Nothing is cropped or resampled. Without `params.canvas` the snippet measures the canvas
itself: it reads the header of every selected file at open (at most MEASURE_MAX files) and takes the largest
height and the largest width. With `params.canvas` only the first file's header is read at open, and a file that
does not fit raises when it is read.

Every file is staged whole with `io.fetch`.
"""
import csv
import re
from collections import Counter
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = re.compile(r"[A-Za-z0-9._~-]+")      # characters that stand for themselves in a url path
PLACEHOLDER = "{name}"
MEASURE_MAX = 500       # the most files whose headers are read at open to find the canvas (each is staged whole)


def _names(text: str, url: str, column: object) -> list[str]:
    """The cells of `column`, one per row, in the manifest's order."""
    reader = csv.reader(StringIO(text, newline=""), strict=True)
    header = next(reader, None)
    if not header or len(set(header)) != len(header):
        raise ValueError(f"{url}: the first line must name the columns, each once; got {header!r}")
    if not isinstance(column, str) or column not in header:
        raise ValueError(f"params.column must be the manifest column that holds the file names, got {column!r}; "
                         f"the columns of {url} are {header}")
    at, names = header.index(column), []
    for cells in reader:
        if not cells:
            continue
        if len(cells) != len(header):
            raise ValueError(f"{url}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
        names.append(cells[at])
    return names


def _offers(names: list[str]) -> str:
    """What the names look like, for an error: how many end in what (from the last `_`, else the extension)."""
    def ending(name: str) -> str:
        cut = name.rfind("_") if "_" in name else name.rfind(".")
        return name[cut:] if cut >= 0 else name
    common = Counter(ending(n) for n in names).most_common(8)
    return (f"{len(names)} rows, e.g. {names[:3]}; the names end in "
            + ", ".join(f"{e!r} ({n} rows)" for e, n in common) + (", ..." if len(common) == 8 else ""))


def _checked(name: str, url: str, column: str) -> str:
    if not NAME.fullmatch(name) or name in (".", ".."):
        raise ValueError(f"{url}: column {column!r} holds {name!r}; a file name may hold letters, digits and ._~- "
                         "only (this snippet does not percent-encode)")
    return name


def _select(names: list[str], url: str, column: str, pattern: list[str], exclude: list[str],
            partner: tuple[str, str] | None, skip_unpaired: bool, count: int | None) -> list[tuple[str, str]]:
    """(row name, partner name or the row name again) of the array's planes, ordered by row name."""
    chosen = [n for n in names if any(fnmatchcase(n, p) for p in pattern)]
    if not chosen:
        raise ValueError(f"{url}: no name in column {column!r} matches params.pattern {pattern}; it has "
                         f"{_offers(names)}")
    chosen = sorted(_checked(n, url, column) for n in chosen if not any(fnmatchcase(n, p) for p in exclude))
    if len(set(chosen)) != len(chosen):
        twice = [n for n, k in Counter(chosen).items() if k > 1]
        raise ValueError(f"{url}: column {column!r} names {len(twice)} selected files twice, e.g. {twice[:3]}")
    pairs = [(n, n) for n in chosen]
    if partner is not None:
        old, new = partner
        odd = [n for n in chosen if n.count(old) != 1]
        if odd:
            raise ValueError(f"{url}: params.partner replaces {old!r}, which must occur once in every selected "
                             f"name; it does not in {len(odd)} of {len(chosen)}, e.g. {odd[:3]}")
        known = set(names)
        pairs = [(n, n.replace(old, new)) for n in chosen]
        alone = [n for n, other in pairs if other not in known]
        if alone and not skip_unpaired:
            raise ValueError(f"{url}: {len(alone)} of the {len(chosen)} selected rows have no partner row "
                             f"({old!r} -> {new!r}), e.g. {alone[:3]}; give unpaired: skip to leave them out (on "
                             f"the raw and on its label), or another partner. The manifest has {_offers(names)}")
        pairs = [(n, _checked(other, url, column)) for n, other in pairs if other in known]
    if not pairs:
        raise ValueError(f"{url}: params.pattern, exclude and unpaired leave no row")
    if count is not None and len(pairs) != count:
        raise ValueError(f"{url}: {len(pairs)} rows are selected, not params.count {count}: the manifest changed, "
                         "or the binding is wrong")
    return pairs


def _header(path: Path, url: str) -> tuple[int, int, np.dtype]:
    """(height, width, dtype) of the file's one grey page, from its header."""
    with tifffile.TiffFile(path) as tif:
        s = tif.series[0]
        if len(tif.series) != 1 or len(tif.pages) != 1 or s.axes != "YX":
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series and "
                             f"{len(tif.pages)} pages; this snippet reads single-page grey (YX) files only")
        return int(s.shape[0]), int(s.shape[1]), np.dtype(s.dtype)


class _Planes:
    axes = "zyx"
    access = "plane"            # one file per z plane: any region of it costs the whole file
    voxel_size_nm = None        # the manifest has none, and TIFF resolution fields of such crops describe print size

    def __init__(self, io: IO, urls: list[str], canvas: tuple[int, int] | None):
        self._io, self._urls = io, urls
        self._sizes: dict[int, tuple[int, int]] = {}        # plane -> (height, width) measured at open
        h, w, self.dtype = _header(io.fetch(urls[0]), urls[0])      # header only: no pixel is decoded at open
        if canvas is None:
            self._sizes[0] = (h, w)
            for k in range(1, len(urls)):
                h, w, dtype = _header(io.fetch(urls[k]), urls[k])
                self._same(dtype, urls[k])
                self._sizes[k] = (h, w)
            canvas = max(h for h, _ in self._sizes.values()), max(w for _, w in self._sizes.values())
        self._canvas = canvas
        self.shape = (len(urls), *canvas)
        self._last: tuple[int, np.ndarray] | None = None    # the last plane built

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        box = region.get("y", slice(None)), region.get("x", slice(None))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(len(self._urls))[sel])[box].copy()   # IndexError when out of range, like numpy
        planes = [self._plane(k)[box] for k in range(len(self._urls))[sel]]
        if not planes:
            return np.empty((0, *np.empty(self._canvas, bool)[box].shape), self.dtype)
        return np.stack(planes)

    def _same(self, dtype: np.dtype, url: str) -> None:
        if dtype != self.dtype:
            raise ValueError(f"{url}: dtype {dtype} differs from the first file's {self.dtype} ({self._urls[0]}); "
                             "all files of one array must have one dtype")

    def _plane(self, k: int) -> np.ndarray:
        """File k at the top left of a canvas of zeros."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        url = self._urls[k]
        path = self._io.fetch(url)
        h, w, dtype = _header(path, url)
        self._same(dtype, url)
        H, W = self._canvas
        if k in self._sizes and self._sizes[k] != (h, w):
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), it was {self._sizes[k][0]}x"
                             f"{self._sizes[k][1]} when the array was opened")
        if h > H or w > W:
            raise ValueError(f"{url}: the file is {h}x{w} (height x width), larger than params.canvas {H}x{W}; "
                             f"nothing is cropped, so the canvas must hold the largest file of the array (at least "
                             f"[{max(h, H)}, {max(w, W)}] for this one), or params.exclude leaves this file to "
                             "another array with a larger canvas")
        plane = np.zeros(self._canvas, self.dtype)
        plane[:h, :w] = tifffile.imread(path)
        self._last = (k, plane)
        return plane


def _patterns(value: object, what: str) -> list[str]:
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(v, str) and v for v in values):
        raise ValueError(f"params.{what} must be a file name pattern (fnmatch: * ? [seq]) or a list of them, e.g. "
                         f"'*_DAPI.tif', got {value!r}")
    return values


def _partner(value: object) -> tuple[str, str]:
    ok = (isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value) and value[0]
          and value[0] != value[1])
    if not ok:
        raise ValueError("params.partner must be [old, new], two different pieces of a file name, e.g. "
                         f"['_DAPI.tif', '_MASK.tif'], got {value!r}")
    return value[0], value[1]


def _canvas(value: object) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2 and all(
        isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value)
    if not ok:
        raise ValueError(f"params.canvas must be [height, width], two positive whole numbers, got {value!r}")
    return value[0], value[1]


def _template(value: object) -> str:
    """params.files, checked to be a path below the manifest's folder with one {name} in it."""
    ok = (isinstance(value, str) and value.count(PLACEHOLDER) == 1 and not value.startswith("/")
          and not any(part in ("", ".", "..") for part in value.split("/"))
          and re.fullmatch(r"[A-Za-z0-9._~/-]+", value.replace(PLACEHOLDER, "x")))
    if not ok:
        raise ValueError(f"params.files must be a file's path beside the manifest with {PLACEHOLDER} once in it, "
                         f"e.g. 'images/{PLACEHOLDER}' (letters, digits and ._~-/ only, no '..'), got {value!r}")
    return str(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    template = _template(p.get("files", PLACEHOLDER))
    exclude = _patterns(p["exclude"], "exclude") if p.get("exclude") is not None else []
    partner = _partner(p["partner"]) if p.get("partner") is not None else None
    canvas = _canvas(p["canvas"]) if p.get("canvas") is not None else None
    if p.get("read") not in (None, "row", "partner"):
        raise ValueError(f"params.read must be 'row' (the default) or 'partner', got {p['read']!r}")
    if p.get("unpaired") not in (None, "skip"):
        raise ValueError(f"params.unpaired must be 'skip' when given, got {p['unpaired']!r}")
    if partner is None and (p.get("read") == "partner" or p.get("unpaired") is not None):
        raise ValueError("params.read: partner and params.unpaired need params.partner, [old, new], e.g. "
                         "['_DAPI.tif', '_MASK.tif']")
    count = p.get("count")
    if count is not None and not (isinstance(count, int) and not isinstance(count, bool) and count > 0):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    names = _names(io.fetch(url).read_text(encoding="utf-8-sig"), url, p.get("column"))
    if p.get("pattern") is None:
        raise ValueError(f"params.pattern is required: the fnmatch pattern(s) of the names this array reads, e.g. "
                         f"'*_DAPI.tif'. Column {p['column']!r} of {url} has {_offers(names)}")
    pairs = _select(names, url, p["column"], _patterns(p["pattern"], "pattern"), exclude, partner,
                    p.get("unpaired") == "skip", count)
    if canvas is None and len(pairs) > MEASURE_MAX:
        raise ValueError(f"{url}: {len(pairs)} files are selected and params.canvas is not given. Without it the "
                         f"header of every file is read at open to find the largest height and width, which "
                         f"stages each file and is done for at most {MEASURE_MAX} files. Give params.canvas "
                         "[height, width] that holds the largest file (a file that does not fit raises with its "
                         "size when it is read), or select fewer rows with params.pattern and params.exclude")
    folder = url[:url.rindex("/") + 1]
    which = 1 if p.get("read") == "partner" else 0
    return _Planes(io, [folder + template.replace(PLACEHOLDER, pair[which]) for pair in pairs], canvas)
