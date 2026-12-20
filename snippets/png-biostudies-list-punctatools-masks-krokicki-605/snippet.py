"""PunctaTools mask renderings named by a BioStudies file list, read as cell ids or as a puncta mask: one row per
z plane.

The url is the tab-separated form of a file list (first line the column names, each further line one file).
`params.column` names the column whose file makes each plane, `params.rows` and `params.drop` choose rows by
their cells, as `png-biostudies-list-pairs-i720` does: an array of that reader on the same list with the same
`rows` and `drop` holds the same rows in the same order, so these labels pair with its images plane for plane.

A file is an 8-bit RGB PNG that draws three things over black: every Cellpose cell in a flat colour of its own,
the puncta found in the cells in white, and over both, near the lower right corner, a white scale bar 10 rows
high (91 or 154 columns wide in the files this was written for) with the label '10 µm' centred below it, whose
letters blend into what they cover. `params.layer` says which annotation the array is:

- `cells`: zyx uint16, 0 on black, else the cell's id: the colours of a file are numbered from 1 in the order in
  which a row by row reading first meets them. A white pixel of a punctum has the id of the cell it lies in;
  what the bar and its label cover has the id (or 0) of the nearest pixel they do not cover.
- `puncta`: zyx uint8, 1 on the white pixels outside the bar and the box of its label, else 0.

`open_array` reads the list and the first row's PNG header; `read` fetches the files of the planes it is asked
for. Every fetch is tried again when it fails in transit (a timeout, a dropped or cut connection, a proxy or
gateway error, a 5xx or 429 answer), 8 times over more than three minutes; one that still fails raises an error
that names its url.
"""
import struct
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
WHITE = 0xFFFFFF
LAYERS = ("cells", "puncta")
BAR = (10, 60)              # the white scale bar the renderer draws: its rows, and the columns it has at least
LABEL = (8, 24, 50)         # the box of the bar's label '10 µm': first and last row below the bar's last row, and
                            # its columns, centred below the bar
NAMED = 3           # values an error shows of a column
SHOWN = 12          # colours an error shows of a file
MOST = 1000         # cell colours a mask may have: a file with more is a photograph, not a rendering of masks
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a fetch that failed in transit
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")


class _Table(NamedTuple):
    url: str
    header: list[str]
    rows: list[list[str]]       # one per file, as many cells as the header


class _Drawn(NamedTuple):
    """What one mask draws, pixel by pixel."""
    key: np.ndarray         # (Y, X) uint32: the colour as r << 16 | g << 8 | b
    bar: tuple[int, int, int]   # first row, first column and number of columns of the scale bar
    covered: np.ndarray     # (Y, X) bool: the bar and the box of its label
    cells: np.ndarray       # the cells' colours, in the order a row by row reading first meets them


class TransitFailure(RuntimeError):
    """A fetch that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (timeouts, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _fetch(io: IO, url: str) -> Path:
    """`io.fetch(url)`, tried again after each of WAITS while it fails in transit; any other error (a 404, the
    byte cap, a host that is not allowed) is raised at once. `io` tries a request four times in 21 s itself;
    ftp.ebi.ac.uk, through a proxy, has answered 502 for longer than that."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return io.fetch(url)
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _few(values: list[str]) -> str:
    return ", ".join(repr(v) for v in values[:NAMED]) + (", ..." if len(values) > NAMED else "")


def _table(io: IO, url: str) -> _Table:
    """The file list at `url`: its column names and its rows, empty lines left out."""
    if "::" in url[url.find("://") + 3:] or url.endswith("/"):
        raise ValueError(f"{url}: this snippet takes the url of one tab-separated BioStudies file list (a plain "
                         "file), not a glob, a zip member or a folder")
    data = _fetch(io, url).read_bytes()
    try:
        if b"\0" in data:
            raise ValueError("it holds NUL bytes")
        lines = [line.split("\t") for line in data.decode("utf-8-sig").splitlines() if line.strip()]
    except ValueError as e:
        raise ValueError(f"{url} is not a text file list ({e}; it starts {data[:24]!r})") from None
    if not lines or (len(lines[0]) == 1 and lines[0][0].lstrip()[:1] in ("[", "{")):
        raise ValueError(f"{url} is not a tab-separated file list (it starts {data[:40]!r}); BioStudies keeps "
                         "each list as .json and as .tsv: give the .tsv")
    header = [c.strip() for c in lines[0]]
    if len(set(header)) != len(header) or "" in header:
        raise ValueError(f"{url}: its first line must name each column once, got {header}")
    rows = []
    for n, cells in enumerate(lines[1:], 2):
        if len(cells) > len(header):
            raise ValueError(f"{url}: non-empty line {n} has {len(cells)} cells for {len(header)} columns {header}")
        rows.append([c.strip() for c in cells] + [""] * (len(header) - len(cells)))
    if not rows:
        raise ValueError(f"{url} names no file: it holds only the column names {header}")
    return _Table(url, header, rows)


def _offers(t: _Table, rows: list[list[str]] | None = None) -> str:
    """The columns of a list, each with its number of distinct cells and the first of them."""
    rows = t.rows if rows is None else rows
    said = []
    for i, name in enumerate(t.header):
        values = list(dict.fromkeys(r[i] for r in rows))
        said.append(f"{name!r} ({len(values)} distinct in {len(rows)} rows: {_few(values)})")
    return "; ".join(said)


def _column(t: _Table, name: object, param: str) -> int:
    if not isinstance(name, str) or name not in t.header:
        raise ValueError(f"params.{param} {'is needed' if name is None else f'{name!r} is no column of the list'}"
                         f": the name of a column of {t.url}, whose columns are {_offers(t)}")
    return t.header.index(name)


def _chosen(t: _Table, keep: dict | None, drop: dict | None) -> list[list[str]]:
    """The rows that params.rows keeps and params.drop does not leave out, in the list's order."""
    rows = t.rows
    for param, choice in (("rows", keep), ("drop", drop)):
        if choice is None:
            continue
        if not isinstance(choice, dict) or not choice:
            raise ValueError(f"params.{param} must be a mapping of column name to fnmatch pattern"
                             f"{'' if param == 'rows' else ' or list of patterns'}, got {choice!r}")
        for name, patterns in choice.items():
            i = _column(t, name, param)
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns) \
                    or (param == "rows" and len(patterns) != 1):
                raise ValueError(f"params.{param}[{name!r}] must be an fnmatch pattern"
                                 f"{'' if param == 'rows' else ' or a list of them'}, got {choice[name]!r}")
            for p in patterns:
                hit = [fnmatchcase(r[i], p) for r in rows]
                if not any(hit):
                    raise ValueError(f"params.{param}: no row{' left' if len(rows) < len(t.rows) else ''} of "
                                     f"{t.url} has a cell in column {name!r} that matches {p!r} (fnmatch, case-"
                                     f"sensitive, `*` also crosses `/`); the {len(rows)} rows hold {_offers(t, rows)}")
                rows = [r for r, h in zip(rows, hit) if h == (param == "rows")]
        if not rows:
            raise ValueError(f"params.drop leaves no row of {t.url}")
    return rows


def _root(url: str, root: object) -> str:
    """The folder the list's paths lie below: params.root, else the submission's Files/ folder when the list is
    below one (a BioStudies list names its files from there), else the list's own folder."""
    if root is None:
        at = url.rfind("/Files/")
        return url[:at + len("/Files/")] if at >= 0 else url[:url.rfind("/") + 1]
    if not isinstance(root, str) or "://" not in root or not root.endswith("/") or "::" in root:
        raise ValueError(f"params.root must be the url of a folder, ending in /, got {root!r}")
    return root


def _file(root: str, cell: str, t: _Table, column: str) -> str:
    """The url of the file a cell names: its path below the root, percent-encoded."""
    parts = cell.split("/")
    if not cell or any(s in ("", ".", "..") for s in parts) or "::" in cell or ":" in parts[0]:
        raise ValueError(f"{t.url}: the cell {cell!r} of column {column!r} is not the path of a file below "
                         f"{root}; the list's columns are {_offers(t)}")
    return root + "".join(chr(b) if b in UNRESERVED else f"%{b:02X}" for b in cell.encode())


def _rgb(key: int) -> str:
    return f"[{key >> 16}, {key >> 8 & 255}, {key & 255}]"


def _size(io: IO, url: str) -> tuple[int, int]:
    """Height and width of a mask, from its PNG header; anything but 8-bit RGB is refused."""
    with open(_fetch(io, url), "rb") as fh:
        head = fh.read(33)
    if head[:8] != PNG or len(head) < 33 or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG (it starts {head[:16]!r}); this snippet reads the mask renderings "
                         "of PunctaTools, 8-bit RGB PNGs: params.column must name the column of those files")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if (depth, colour) != (8, 2):
        raise ValueError(f"{url}: a PNG of colour type {colour} with {depth} bits per sample; this snippet reads "
                         "the mask renderings of PunctaTools, which are 8-bit RGB (colour type 2): cells in flat "
                         "colours and puncta in white on black")
    return height, width


def _colours(key: np.ndarray) -> str:
    """The colours of a mask with their pixel counts, the most frequent first."""
    values, counts = np.unique(key, return_counts=True)
    order = np.argsort(-counts, kind="stable")[:SHOWN]
    said = ", ".join(f"{_rgb(int(values[i]))} {int(counts[i])} px" for i in order)
    return f"{len(values)} colours: {said}{', ...' if len(values) > SHOWN else ''}"


def _bar(key: np.ndarray, url: str) -> tuple[int, int, int]:
    """First row, first column and number of columns of the scale bar: the one rectangle of BAR[0] rows and
    BAR[1] or more columns that is all white and has straight edges, i.e. the row above it, the row below it and
    the columns before and after it are each white on less than half their length (a punctum may touch the bar;
    a large punctum has no such edges)."""
    white = key == WHITE
    height, width = white.shape
    rows, least = BAR
    found: list[tuple[int, int, int]] = []
    if height >= rows and width >= least:
        down = np.zeros((height + 1, width), np.int32)
        down[1:] = white.cumsum(0)
        through = np.zeros((height - rows + 1, width + 2), bool)        # white through `rows` rows from here on
        through[:, 1:-1] = down[rows:] - down[:-rows] == rows
        ys, xs = np.nonzero(through[:, 1:] != through[:, :-1])          # a row's runs: start, end, start, end
        for y, x, end in zip(ys[0::2].tolist(), xs[0::2].tolist(), xs[1::2].tolist()):
            if end - x < least:
                continue
            edges = [white[y - 1, x:end] if y else None, white[y + rows, x:end] if y + rows < height else None,
                     white[y:y + rows, x - 1] if x else None, white[y:y + rows, end] if end < width else None]
            if all(e is None or 2 * np.count_nonzero(e) < e.size for e in edges):
                found.append((y, x, end - x))
    if len(found) != 1:
        said = "none" if not found else f"{len(found)}, as (first row, first column, columns) {found[:SHOWN]}"
        raise ValueError(f"{url}: a mask rendering of PunctaTools has one white scale bar, a rectangle of {rows} "
                         f"rows and {least} or more columns with straight edges, drawn over the masks with its "
                         f"label below; this file has {said}, so its puncta cannot be told from what the "
                         f"renderer drew over them. It has {height} rows and {width} columns and {_colours(key)}")
    return found[0]


def _drawn(key: np.ndarray, url: str) -> _Drawn:
    """What a mask draws: where its scale bar and the box of the bar's label are, and which colours are cells.
    A cell's colour is one that occurs outside the bar and that box and is neither black nor white. The first
    pixel of the first row does not count: the renderer leaves a colour of its own there."""
    y, x, columns = bar = _bar(key, url)
    covered = np.zeros(key.shape, bool)
    covered[y:y + BAR[0], x:x + columns] = True
    below, left = y + BAR[0] - 1, x + (columns - LABEL[2]) // 2
    covered[below + LABEL[0]:below + LABEL[1] + 1, max(left, 0):left + LABEL[2]] = True
    seen = ~covered
    seen[0, 0] = False
    values, first = np.unique(key[seen], return_index=True)
    cell = (values != 0) & (values != WHITE)
    if np.count_nonzero(cell) > MOST:
        raise ValueError(f"{url} is no rendering of masks: beside black and white it has {np.count_nonzero(cell)} "
                         f"colours, and a mask has one per cell (at most {MOST} are read). params.column must "
                         f"name the column of the masks, not of the images they annotate. The file has {_colours(key)}")
    return _Drawn(key, bar, covered, values[cell][np.argsort(first[cell], kind="stable")])


def _spread(ids: np.ndarray, todo: np.ndarray, least: int) -> np.ndarray:
    """Gives each pixel of `todo` (indices into the flattened `ids`, which holds -1 there) the id of the nearest
    pixel whose id is `least` or more, steps counted through `todo` pixels that share an edge; of several as near,
    the one first reached from above, below, the left, the right. Returns the pixels that none reaches."""
    height, width = ids.shape
    flat = ids.reshape(-1)
    while todo.size:
        y, x = np.divmod(todo, width)
        found = np.full(todo.size, -1, flat.dtype)
        for inside, step in ((y > 0, -width), (y < height - 1, width), (x > 0, -1), (x < width - 1, 1)):
            beside = np.where(inside, flat[np.where(inside, todo + step, todo)], -1)
            take = (found < 0) & (beside >= least)
            found[take] = beside[take]
        got = found >= 0
        if not got.any():
            break
        flat[todo[got]] = found[got]
        todo = todo[~got]
    return todo


def _puncta(d: _Drawn) -> np.ndarray:
    return ((d.key == WHITE) & ~d.covered).astype(np.uint8)


def _cells(d: _Drawn) -> np.ndarray:
    """Cell ids: the colours numbered from 1; -1 first on every pixel that shows no cell and no background (the
    white of puncta, the bar, the label's letters and the shades around them, the renderer's first pixel)."""
    lut_keys = np.concatenate(([0], d.cells)).astype(np.uint32)
    order = np.argsort(lut_keys, kind="stable")
    at = np.searchsorted(lut_keys[order], d.key)
    at[at == len(order)] = 0
    ids = np.where(lut_keys[order][at] == d.key, order[at], -1).astype(np.int32)
    # a punctum lies in a cell: its pixels take the id of the nearest cell pixel, and 0 where no cell touches it
    left = _spread(ids, np.flatnonzero((d.key == WHITE) & ~d.covered), 1)
    ids.reshape(-1)[left] = 0
    # what the renderer drew over the masks hides cell or background: the nearest pixel that shows says which
    left = _spread(ids, np.flatnonzero(ids < 0), 0)
    ids.reshape(-1)[left] = 0
    return ids.astype(np.uint16)


class _Rows:
    def __init__(self, io: IO, urls: list[str], layer: str):
        self._io, self._urls, self._layer = io, urls, layer
        self._last: tuple[int, np.ndarray] | None = None
        self._first = _size(io, urls[0])
        self.axes = "zyx"
        self.shape = (len(urls), *self._first)
        self.dtype = np.dtype("uint16" if layer == "cells" else "uint8")
        self.voxel_size_nm = None       # neither the list nor a PNG states one; the drawn bar is not read as one
        self.access = "plane"           # one file per plane, fetched and decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        rest = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[rest]       # IndexError when out of range, like numpy
        planes = [self._plane(k)[rest] for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *rest)]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:    # kept: a plane's ids are numbered over the whole plane
            d = _drawn(self.key(k), self._urls[k])
            self._last = (k, _cells(d) if self._layer == "cells" else _puncta(d))
        return self._last[1]

    def key(self, k: int) -> np.ndarray:
        """The colours of plane k, one number per pixel."""
        url = self._urls[k]
        size = _size(self._io, url)
        if size != self._first:
            raise ValueError(f"{url}: {size[0]} rows by {size[1]} columns differs from the first file's "
                             f"{self._first[0]} by {self._first[1]}; the files of one array must agree. Leave its "
                             "row out with params.drop (a pattern for a cell of it, on this array and on each "
                             "array paired with it) and bind it as an array of its own with params.rows")
        a = imagecodecs.png_decode(_fetch(self._io, url).read_bytes())
        if a.shape != (*size, 3) or a.dtype != np.uint8:
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, but its header says uint8 {(*size, 3)}")
        return a[..., 0].astype(np.uint32) << 16 | a[..., 1].astype(np.uint32) << 8 | a[..., 2]


def _layers(array: _Rows, url: str) -> str:
    """What the first file offers for each layer, for the error of a missing or unknown params.layer."""
    d = _drawn(array.key(0), url)
    counts = {int(v): int(n) for v, n in zip(*np.unique(d.key, return_counts=True))}
    puncta = int(_puncta(d).sum())
    cells = ", ".join(f"{_rgb(int(c))} {counts[int(c)]} px" for c in d.cells[:SHOWN])
    return (f"'cells' (ids of the {len(d.cells)} cell colours, in reading order {cells}"
            f"{', ...' if len(d.cells) > SHOWN else ''}) or 'puncta' (1 on the {puncta} white px of puncta; the "
            f"other {counts.get(WHITE, 0) - puncta} white px are the scale bar of {d.bar[2]} columns at row "
            f"{d.bar[0]}, column {d.bar[1]} and its label). The file has {_colours(d.key)}")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    count, layer = p.get("count"), p.get("layer")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
        raise ValueError(f"params.count must be a whole number, 0 or more, got {count!r}")
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated file list, got {len(src.urls)}")
    t = _table(io, src.urls[0])
    at = _column(t, p.get("column"), "column")
    rows = _chosen(t, p.get("rows"), p.get("drop"))
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but the list gives {len(rows)} rows (params.rows "
                         f"{p.get('rows')!r}, params.drop {p.get('drop')!r}; first {rows[0][at]!r}, last "
                         f"{rows[-1][at]!r}); the list has changed, or the count is another array's")
    root = _root(t.url, p.get("root"))
    column = t.header[at]
    seen: dict[str, int] = {}
    for n, r in enumerate(rows):
        if seen.setdefault(r[at], n) != n:
            other = [f"{h!r} ({rows[seen[r[at]]][i]!r} and {r[i]!r})" for i, h in enumerate(t.header)
                     if rows[seen[r[at]]][i] != r[i]]
            raise ValueError(f"two rows of {t.url} name {r[at]!r} in column {column!r}, and a file is one plane. "
                             f"They differ in column {', '.join(other) or '(none)'}: keep one of them with params.rows")
    urls = [_file(root, r[at], t, column) for r in rows]
    array = _Rows(io, urls, layer if layer in LAYERS else LAYERS[0])
    if not isinstance(layer, str) or layer not in LAYERS:
        raise ValueError(f"params.layer {'is needed' if layer is None else f'{layer!r} is not a layer'}: a mask "
                         f"draws two annotations, and the array is one of them. {urls[0]} offers "
                         f"{_layers(array, urls[0])}")
    return array
