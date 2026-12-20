"""Rendered segmentation PNGs (one flat colour per cell on black, puncta drawn over them in white, a scale bar
with its caption in a corner) and the images they belong to, as the rows of one tab-separated BioStudies file
list pair them: one row per z plane.

The url is the list (.tsv: first line the column names, then one line per file; an annotation list names the
annotation in `Files` and its image in `source_image`). `params.column` names the column whose file makes each
plane, `params.rows` and `params.drop` choose rows by their cells, and arrays that take the same list with the
same `rows` and `drop` hold the same rows in the same order. `params.layer` says what a plane is:

- `image`: the PNG as stored, 8-bit grey or colour, samples as a c axis (zcyx, or zyx for grey).
- `cells`: the cells of a rendered mask as ids (zyx uint32). Every colour but black and white is a cell's, and
  every 4-connected piece of one colour is an object with an id of its own, 1, 2, ... in the order of the
  pieces' first pixels (top row first, left to right); black is 0. With `same_colour: merge` all pixels of one
  colour are one cell instead, numbered in the order of the colours' first pixels.
- `puncta`: 1 where a rendered mask is white, the scale bar and its caption left out, else 0 (zyx uint8).

What is drawn over the cells hides them, so `cells` gives each such pixel (a white punctum, the scale bar, a
pixel of its caption, the top-left pixel when it holds a value of its own) to the nearest pixel that is not
hidden, cell or background, counted in steps to a 4-neighbour through hidden pixels: a punctum inside a cell is
that cell, one across a border is divided between the two sides. Of several equally near, the id that more of
the pixel's nearest neighbours hold wins, then the lower id (background first).

The scale bar is found in each file, not assumed: of the pixels that lie in an all-white window 6 pixels tall
and 48 wide, the largest 4-connected region that fills its bounding box and is at least 8 times as wide as tall.
A punctum that touches the bar is narrower than that window and stays a punctum. The caption is looked for
below the bar, in its columns, down to 3 times its thickness: there a pixel is caption when it is white or of a
colour that no pixel outside the bar and that box has (the caption is anti-aliased, so its rim holds blends of
white with what lies under it; the puncta and the cells are not, so no other pixel of a file is a blend). A
mask without such a bar raises.

`open_array` reads the list and the first file's header; `read` fetches and decodes the files of the planes it
is asked for, whole (a PNG is inflated from its start). Every fetch is tried again when it fails in transit.
"""
import struct
import time
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, NamedTuple, TypeVar

import imagecodecs
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

PNG = b"\x89PNG\r\n\x1a\n"
HEADER = 33                                 # signature, then the IHDR chunk: length 4, type 4, data 13, CRC 4
SAMPLES = {0: 1, 2: 3, 4: 2, 6: 4}          # PNG colour type -> samples per pixel; 3 (palette) is not read
LAYERS = {"image": "the PNG's samples as stored (a raw)",
          "cells": "a rendered mask's cells as ids (a label, uint32)",
          "puncta": "a rendered mask's white puncta as 1, the scale bar and its caption left out (a label, uint8)"}
SAME_COLOUR = {"split": "every 4-connected piece of a colour is an object with an id of its own",
               "merge": "all pixels of one colour are one cell with one id"}
WHITE = 0xFFFFFF
BAR_THICKNESS, BAR_ASPECT = 6, 8            # a scale bar is at least this tall and this many times as wide as tall
CAPTION_DEPTH = 3                           # the caption lies within this many bar thicknesses below the bar
WAITS = (2, 4, 8, 16, 32, 64, 64)           # seconds before each further try of a request that failed in transit
NAMED = 3                                   # cells of a column an error shows
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
T = TypeVar("T")


class _Table(NamedTuple):
    url: str
    header: list[str]
    rows: list[list[str]]       # one per file, as many cells as the header


class TransitFailure(RuntimeError):
    """A request that still failed in transit after its last try; the message names the url and the last error."""


def _transient(e: Exception) -> bool:
    """A failure worth asking again for: the HTTP client's transport errors (a timeout, a connection dropped or
    cut inside a body, a proxy that answers 502 for the host), 5xx/429/408 answers, and the plain OSError `io`
    raises for a body of the wrong length. Told by class name: a snippet may not import the client."""
    names = {c.__name__ for c in type(e).__mro__}
    if "TransportError" in names or "ProxyError" in names:
        return True
    if "HTTPStatusError" in names:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return isinstance(status, int) and (status >= 500 or status in (408, 429))
    return type(e) is OSError and e.errno is None       # not FileNotFoundError and the like: those are final


def _again(url: str, ask: Callable[[], T]) -> T:
    """`ask()`, tried again after each of WAITS while it fails in transit; any other error (a 404, the byte cap,
    a host that is not allowed) is raised at once. ftp.ebi.ac.uk, reached through a proxy, has answered 502 for
    longer than the four tries in 21 s that `io` makes itself."""
    started = time.monotonic()
    for attempt in range(len(WAITS) + 1):
        try:
            return ask()
        except NeedsFetch:
            raise
        except Exception as e:
            if not _transient(e):
                raise
            if attempt == len(WAITS):
                raise TransitFailure(f"{url}: {type(e).__name__}: {e} (still failing on try {attempt + 1}, "
                                     f"{time.monotonic() - started:.0f} s after the first)") from e
        time.sleep(WAITS[attempt])
    raise AssertionError("unreachable")


def _fetch(io: IO, url: str) -> Path:
    return _again(url, lambda: io.fetch(url))


def _head(io: IO, url: str) -> bytes:
    """The first HEADER bytes of a file, by range where the host reads ranges."""
    def ranged() -> bytes:
        with io.open(url) as fh:
            return fh.read(HEADER)
    try:
        return _again(url, ranged)
    except NeedsFetch:
        with open(_fetch(io, url), "rb") as fh:
            return fh.read(HEADER)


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


def _chosen(t: _Table, keep: object, drop: object) -> list[list[str]]:
    """The rows that params.rows keeps and params.drop does not leave out, in the list's order. Within a column
    a row needs to match one of the patterns; `rows` on several columns keeps the rows that match in each."""
    rows = t.rows
    for param, choice in (("rows", keep), ("drop", drop)):
        if choice is None:
            continue
        if not isinstance(choice, dict) or not choice:
            raise ValueError(f"params.{param} must be a mapping of column name to an fnmatch pattern or a list of "
                             f"them, got {choice!r}")
        for name, patterns in choice.items():
            i = _column(t, name, param)
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns):
                raise ValueError(f"params.{param}[{name!r}] must be an fnmatch pattern or a list of them, got "
                                 f"{choice[name]!r}")
            hit = [False] * len(rows)
            for p in patterns:
                one = [fnmatchcase(r[i], p) for r in rows]
                if not any(one):
                    raise ValueError(f"params.{param}: no row{' left' if len(rows) < len(t.rows) else ''} of "
                                     f"{t.url} has a cell in column {name!r} that matches {p!r} (fnmatch, case-"
                                     f"sensitive, `*` also crosses `/`); the {len(rows)} rows hold {_offers(t, rows)}")
                hit = [a or b for a, b in zip(hit, one)]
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


def _layout(head: bytes, url: str) -> tuple[int, int, int]:
    """(height, width, samples per pixel) from the first HEADER bytes of an 8-bit PNG."""
    if head[:8] != PNG or len(head) < HEADER or head[12:16] != b"IHDR":
        raise ValueError(f"{url} is not a PNG file (it starts {head[:16]!r}); params.column must name the column "
                         "of the list whose files are the PNGs of this array")
    width, height, depth, colour = struct.unpack(">IIBB", head[16:26])
    if colour not in SAMPLES or depth != 8:
        raise ValueError(f"{url}: a PNG of colour type {colour} with {depth} bits per sample; this snippet reads "
                         "8-bit grey and colour PNGs (colour type 3 is a palette, whose stored values a decoder "
                         "replaces)")
    return height, width, SAMPLES[colour]


def _regions(key: np.ndarray) -> tuple[np.ndarray, int]:
    """The 4-connected regions of equal value in a 2D array: a number per pixel, 0, 1, ... in the order of the
    regions' first pixels (top row first, left to right), and how many there are. The runs of equal value along
    the rows are joined where two in adjoining rows touch, each region taking its lowest run."""
    h, w = key.shape
    start = np.ones((h, w), bool)
    start[:, 1:] = key[:, 1:] != key[:, :-1]
    run = (np.cumsum(start.ravel()) - 1).reshape(h, w)
    n = int(run[-1, -1]) + 1
    same = key[1:] == key[:-1]
    pairs = np.unique(run[:-1][same].astype(np.int64) * n + run[1:][same])
    a, b = pairs // n, pairs % n
    low = np.arange(n)
    while True:
        new = low.copy()
        m = np.minimum(low[a], low[b])
        np.minimum.at(new, a, m)
        np.minimum.at(new, b, m)
        new = new[new]
        if np.array_equal(new, low):
            break
        low = new
    roots, number = np.unique(low, return_inverse=True)     # a region's lowest run is its first, so this is the order
    return number[run], len(roots)


def _bar(white: np.ndarray, url: str) -> tuple[int, int, int, int]:
    """The scale bar of a mask as (top, bottom, left, right), the last row and column included: of the pixels
    that lie in an all-white window BAR_THICKNESS tall and BAR_ASPECT times as wide, the largest 4-connected
    region that fills its bounding box. What touches the bar (a punctum, the caption) is narrower than the
    window and so no part of it."""
    h, w = white.shape
    th, tw = BAR_THICKNESS, BAR_THICKNESS * BAR_ASPECT
    found: list[tuple[int, int, int, int, int]] = []        # (pixels, top, bottom, left, right)
    if h >= th and w >= tw:
        total = np.zeros((h + 1, w + 1), np.int64)
        total[1:, 1:] = white.cumsum(axis=0).cumsum(axis=1)
        full = (total[th:, tw:] - total[:-th, tw:] - total[th:, :-tw] + total[:-th, :-tw]) == th * tw
        ys, xs = np.nonzero(full)                           # the top-left corners of the all-white windows
        mark = np.zeros((h + 1, w + 1), np.int64)
        np.add.at(mark, (ys, xs), 1)
        np.add.at(mark, (ys + th, xs), -1)
        np.add.at(mark, (ys, xs + tw), -1)
        np.add.at(mark, (ys + th, xs + tw), 1)
        solid = mark.cumsum(axis=0).cumsum(axis=1)[:h, :w] > 0      # every pixel of those windows
        regions, n = _regions(solid)
        at = np.flatnonzero(solid.ravel())
        ids = regions.ravel()[at]
        ys, xs = np.divmod(at, w)
        size = np.bincount(ids, minlength=n)
        top, left, bottom, right = np.full(n, h), np.full(n, w), np.full(n, -1), np.full(n, -1)
        np.minimum.at(top, ids, ys)
        np.maximum.at(bottom, ids, ys)
        np.minimum.at(left, ids, xs)
        np.maximum.at(right, ids, xs)
        tall, wide = bottom - top + 1, right - left + 1
        for i in np.flatnonzero((size > 0) & (size == tall * wide) & (wide >= BAR_ASPECT * tall)):
            found.append((int(size[i]), int(top[i]), int(bottom[i]), int(left[i]), int(right[i])))
        found.sort(reverse=True)
    if not found or (len(found) > 1 and found[0][0] == found[1][0]):
        said = "; ".join(f"{r - x + 1} x {b - y + 1} px at x {x}, y {y}" for _, y, b, x, r in found[:NAMED]) or "none"
        raise ValueError(f"{url}: a rendered mask holds one scale bar, which is left out of the puncta: a solid "
                         f"white rectangle at least {BAR_THICKNESS} px tall and {BAR_ASPECT} times as wide as tall, "
                         f"the largest of the file. This file's {int(white.sum())} white pixels hold: {said}. A "
                         "file drawn otherwise is not read: leave its row out with params.drop on every array of "
                         "the pair")
    return found[0][1:]


def _fill(ids: np.ndarray, hidden: np.ndarray) -> None:
    """Give every hidden pixel the id of the nearest pixel that is not hidden, in steps to a 4-neighbour through
    hidden pixels: ring by ring, a pixel takes the id that most of its neighbours of the ring before hold, the
    lowest of them on a tie. Hidden pixels that no step reaches (a file hidden everywhere) stay 0."""
    h, w = ids.shape
    work = np.full((h + 2, w + 2), -1, np.int64)        # -1: not known, on the frame around the plane as well
    work[1:-1, 1:-1] = np.where(hidden, -1, ids)
    todo = np.flatnonzero(work.ravel() == -1)
    row = w + 2
    todo = todo[(todo // row >= 1) & (todo // row <= h) & (todo % row >= 1) & (todo % row <= w)]
    flat = work.ravel()
    while len(todo):
        near = np.stack([flat[todo - row], flat[todo - 1], flat[todo + 1], flat[todo + row]], axis=1)
        reached = (near >= 0).any(axis=1)
        if not reached.any():
            break
        near = near[reached]
        votes = (near[:, :, None] == near[:, None, :]).sum(axis=2)       # how many neighbours hold each one's id
        votes[near < 0] = 0
        best = votes.max(axis=1, keepdims=True)
        flat[todo[reached]] = np.where(votes == best, near, np.iinfo(np.int64).max).min(axis=1)
        todo = todo[~reached]
    ids[hidden] = np.maximum(work[1:-1, 1:-1][hidden], 0)


def _mask(rgb: np.ndarray, url: str, split: bool) -> tuple[np.ndarray, np.ndarray]:
    """(cell ids uint32, puncta uint8) of one rendered mask, an (Y, X, 3) array of 8-bit samples."""
    key = (rgb[..., 0].astype(np.uint32) << 16) | (rgb[..., 1].astype(np.uint32) << 8) | rgb[..., 2]
    h, w = key.shape
    white = key == WHITE
    top, bottom, left, right = _bar(white, url)
    drawn = np.zeros((h, w), bool)                      # the bar, its caption and the top-left pixel
    drawn[top:bottom + 1, left:right + 1] = True
    box = np.s_[bottom + 1:bottom + 1 + CAPTION_DEPTH * (bottom - top + 1), left:right + 1]     # the caption's
    outside = np.ones((h, w), bool)
    outside[top:box[0].stop, left:right + 1] = False
    drawn[box] = white[box] | ~np.isin(key[box], np.unique(key[outside]))
    if key[0, 0] not in (0, WHITE) and int((key == key[0, 0]).sum()) == 1:
        drawn[0, 0] = True          # most files keep a number of their own there, near black and of no cell
    hidden = white | drawn
    cell = ~hidden & (key != 0)
    colours, first, number = np.unique(key[cell], return_index=True, return_inverse=True)
    order = np.empty(len(colours), np.int64)
    order[np.argsort(first, kind="stable")] = np.arange(1, len(colours) + 1)    # ids in the order of first pixels
    ids = np.zeros((h, w), np.int64)
    ids[cell] = order[number]
    _fill(ids, hidden)
    if split:
        regions, _ = _regions(ids)
        inside = ids > 0
        pieces, number = np.unique(regions[inside], return_inverse=True)        # ascending: the order of first pixels
        ids[inside] = number + 1
    return ids.astype(np.uint32), (white & ~drawn).astype(np.uint8)


class _Planes:
    def __init__(self, io: IO, urls: list[str], layer: str, split: bool):
        self._io, self._urls, self._layer, self._split = io, urls, layer, split
        self._last: tuple[int, np.ndarray] | None = None
        self._first = h, w, s = _layout(_head(io, urls[0]), urls[0])
        if layer != "image" and s != 3:
            raise ValueError(f"{urls[0]}: a PNG of {s} sample(s) per pixel is no rendered mask (RGB: one flat colour "
                             f"per cell on black, puncta in white), which params.layer {layer!r} reads; "
                             "params.layer 'image' reads a PNG as it is stored")
        image = layer == "image" and s > 1
        self.axes = "zcyx" if image else "zyx"
        self.shape = (len(urls), s, h, w) if image else (len(urls), h, w)
        self.dtype = np.dtype("uint32" if layer == "cells" else "uint8")
        self.voxel_size_nm = None       # neither the list nor a PNG states one
        self.access = "plane"           # one file per plane, fetched and decoded whole

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        z, *rest = (region.get(a, slice(None)) for a in self.axes)
        rest = tuple(rest)
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z])[rest]       # IndexError when out of range, like numpy
        planes = [self._plane(k)[rest] for k in range(self.shape[0])[z]]
        return np.stack(planes) if planes else np.empty((0, *self.shape[1:]), self.dtype)[(slice(None), *rest)]

    def _plane(self, k: int) -> np.ndarray:
        if self._last is None or self._last[0] != k:    # kept, so the boxes of one plane decode its file once
            self._last = (k, self._decoded(k))
        return self._last[1]

    def _decoded(self, k: int) -> np.ndarray:
        url = self._urls[k]
        data = _fetch(self._io, url).read_bytes()
        lay = _layout(data[:HEADER], url)
        if lay != self._first:
            raise ValueError(f"{url} (plane {k}): {lay[1]} x {lay[0]} px with {lay[2]} sample(s), but the first "
                             f"file of the array, {self._urls[0]}, is {self._first[1]} x {self._first[0]} px with "
                             f"{self._first[2]}; the files of one array must agree. Bind the rows of each size as "
                             "an array of their own with params.rows and params.drop (the same on every array of "
                             "a pair): files of one microscope session, named alike, are of one size")
        a = imagecodecs.png_decode(data)
        if a.dtype != np.uint8 or a.shape != ((lay[0], lay[1]) if lay[2] == 1 else lay):
            raise ValueError(f"{url}: decoded as {a.dtype} {a.shape}, but its header says uint8 {lay}")
        if self._layer == "image":
            return a if a.ndim == 2 else np.ascontiguousarray(np.moveaxis(a, 2, 0))
        ids, puncta = _mask(a, url, self._split)
        return ids if self._layer == "cells" else puncta


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated file list, got {len(src.urls)}")
    layer, same = p.get("layer"), p.get("same_colour")
    if layer not in LAYERS:
        raise ValueError(f"params.layer {'is needed' if layer is None else f'{layer!r} is not known'}: what a plane "
                         "is, one of " + "; ".join(f"{k!r}, {v}" for k, v in LAYERS.items()))
    if same is not None and (layer != "cells" or same not in SAME_COLOUR):
        raise ValueError(f"params.same_colour {same!r}: it goes with params.layer 'cells' only and is one of "
                         + "; ".join(f"{k!r}, {v}" for k, v in SAME_COLOUR.items()) + " ('split' without it)")
    count = p.get("count")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a whole number above 0, got {count!r}")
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
            raise ValueError(f"two rows of {t.url} name {r[at]!r} in column {column!r}, and a file is one plane: "
                             "keep one of them with params.rows or params.drop")
    return _Planes(io, [_file(root, r[at], t, column) for r in rows], layer, same != "merge")
