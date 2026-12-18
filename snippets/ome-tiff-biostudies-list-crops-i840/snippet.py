"""Single-object OME-TIFF crops (CZYX, ZYX, CYX or YX) and their one-plane masks, as the rows of one
tab-separated BioStudies file list pair them, read as one array: a slot per row, the slots along z.

The url is the list (first line the column names; each further line one file, an annotation list naming in
`source_image` the image its file annotates). `params.column` names the column whose file is each row's crop,
`params.rows` and `params.drop` choose rows by their cells, so two arrays that take the same list with the same
`rows` and `drop` hold the same rows in the same order and pair slot for slot by the list's own word.

Row k of the chosen rows is the z planes k * depth to k * depth + depth - 1, depth being the z planes of every
crop (those of the first; another depth raises). The crops may differ in height and width: with several rows
every slot has `params.canvas` [height, width], the file's pixels unchanged at its origin and 0 beyond them; one
chosen row is read at its own shape, without fill.

`params.mask_of` makes the array the masks of the crops in another column: each file is ONE plane (YX), of the
height and width of the crop the `mask_of` column names in its row, and is repeated on each z plane of that crop.

`open_array` reads the list and the first row's files; `read` fetches the files of the slots it is asked for,
each whole (they are crops, below the 1 MiB that a range read costs). Every fetch is tried again when it fails
in transit (a timeout, a dropped or cut connection, a proxy or gateway error, a 5xx or 429 answer), 8 times
over more than three minutes; one that still fails raises an error that names its url.
"""
import time
import xml.etree.ElementTree as ET
from fnmatch import fnmatchcase
from pathlib import Path
from typing import NamedTuple

import numpy as np
import tifffile

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAMED = 3           # values an error shows of a column
MEASURED = 200      # the most rows whose files are opened to name a missing canvas (two requests a file)
WAITS = (2, 4, 8, 16, 32, 64, 64)       # seconds before each further try of a fetch that failed in transit
UNRESERVED = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/")
NM = {"m": 1e9, "cm": 1e7, "mm": 1e6, "µm": 1e3, "μm": 1e3, "um": 1e3, "micron": 1e3, "nm": 1.0, "pm": 1e-3, "Å": 0.1}


class _Table(NamedTuple):
    url: str
    header: list[str]
    rows: list[list[str]]       # one per file, as many cells as the header


class _Layout(NamedTuple):
    channels: int | None        # None: the file has no c axis
    depth: int                  # z planes; 1 for a file without a z axis
    height: int
    width: int
    dtype: np.dtype
    order: str                  # the axes before y and x, in the file's page order: "", "C", "Z", "CZ" or "ZC"
    voxel_size_nm: dict[str, float] | None

    def said(self) -> str:
        c = "" if self.channels is None else f"{self.channels} channels x "
        return f"{self.dtype} {c}{self.depth} z x {self.height} x {self.width}"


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
    del data
    if not lines or (len(lines[0]) == 1 and lines[0][0].lstrip()[:1] in ("[", "{")):
        start = "\t".join(lines[0])[:40] if lines else ""
        raise ValueError(f"{url} is not a tab-separated file list (it starts {start!r}); BioStudies keeps each "
                         "list as .json and as .tsv: give the .tsv")
    header = [c.strip() for c in lines[0]]
    if len(set(header)) != len(header) or "" in header:
        raise ValueError(f"{url}: its first line must name each column once, got {header}")
    rows = lines[1:]
    for n, cells in enumerate(rows):
        if len(cells) != len(header):
            if len(cells) > len(header):
                raise ValueError(f"{url}: non-empty line {n + 2} has {len(cells)} cells for {len(header)} "
                                 f"columns {header}")
            rows[n] = cells + [""] * (len(header) - len(cells))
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
    """The rows that params.rows keeps and params.drop does not leave out, in the list's order. A row is kept
    when, in every column `rows` names, its cell matches one of that column's patterns."""
    rows = t.rows
    for param, choice in (("rows", keep), ("drop", drop)):
        if choice is None:
            continue
        if not isinstance(choice, dict) or not choice:
            raise ValueError(f"params.{param} must be a mapping of column name to fnmatch pattern or list of "
                             f"patterns, got {choice!r}")
        for name, patterns in choice.items():
            i = _column(t, name, param)
            patterns = [patterns] if isinstance(patterns, str) else patterns
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) for p in patterns):
                raise ValueError(f"params.{param}[{name!r}] must be an fnmatch pattern or a list of them, got "
                                 f"{choice[name]!r}")
            hit = [False] * len(rows)
            for p in patterns:
                plain = not any(ch in p for ch in "*?[")        # a whole cell: no pattern to run on a long list
                one = [r[i] == p for r in rows] if plain else [fnmatchcase(r[i], p) for r in rows]
                if not any(one):
                    raise ValueError(f"params.{param}: no row{' left' if len(rows) < len(t.rows) else ''} of "
                                     f"{t.url} has a cell in column {name!r} that matches {p!r} (fnmatch, case-"
                                     f"sensitive, `*` also crosses `/`); the {len(rows)} rows hold {_offers(t, rows)}")
                hit = [a or b for a, b in zip(hit, one)]
            rows = [r for r, h in zip(rows, hit) if h == (param == "rows")]
        if not rows:
            raise ValueError(f"params.{param} leaves no row of {t.url}")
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


def _voxel_size(xml: str | None, depth: int) -> dict[str, float] | None:
    """What the first image of an OME document says of its pixels' size (PhysicalSizeX/Y/Z and their units,
    micrometres when none is named) in nm, or None unless it gives x and y (and z for a file with z planes)."""
    if not xml:
        return None
    try:
        pixels = next((e for e in ET.fromstring(xml).iter() if e.tag.rsplit("}", 1)[-1] == "Pixels"), None)
    except ET.ParseError:
        return None
    out: dict[str, float] = {}
    for axis in ("z", "y", "x") if depth > 1 else ("y", "x"):
        size = None if pixels is None else pixels.get(f"PhysicalSize{axis.upper()}")
        unit = NM.get("µm" if pixels is None else pixels.get(f"PhysicalSize{axis.upper()}Unit", "µm"))
        try:
            nm = float(size) * unit     # TypeError when either is missing
        except (TypeError, ValueError):
            return None
        if not 0 < nm < float("inf"):
            return None
        out[axis] = nm
    return out


def _crop(io: IO, url: str, pages: list[tuple[int, int]] | None = None) -> tuple[_Layout, list[np.ndarray]]:
    """The layout of a crop file by its header and the planes asked for, each a (channel, z) pair, as (Y, X)
    arrays with the values as stored. A file without a c or z axis has the one index 0 there."""
    path = _fetch(io, url)
    with open(path, "rb") as fh:
        head = fh.read(4)
    if head not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        raise ValueError(f"{url} is not a TIFF (it starts {head!r}); params.column must name the column of the "
                         "crops, OME-TIFF files")
    with tifffile.TiffFile(path) as tif:
        series = tif.series[0]
        axes, shape = series.axes, tuple(series.shape)
        order = axes[:-2]
        if len(tif.series) != 1 or axes[-2:] != "YX" or order not in ("", "C", "Z", "CZ", "ZC") \
                or len(series.pages) != int(np.prod(shape[:-2])):
            raise ValueError(f"{url}: a TIFF of {len(tif.pages)} pages in {len(tif.series)} series, the first with "
                             f"axes {axes!r} {shape}; this snippet reads crops of one series with one page per "
                             "plane and axes CZYX, ZCYX, ZYX, CYX or YX, as an OME-TIFF states them (no time "
                             "points, no samples per pixel)")
        sizes = dict(zip(order, shape))
        lay = _Layout(sizes.get("C"), sizes.get("Z", 1), shape[-2], shape[-1], np.dtype(series.dtype), order,
                      _voxel_size(tif.ome_metadata if tif.is_ome else None, sizes.get("Z", 1)))
        planes = []
        for c, z in pages or []:
            at = {"": 0, "C": c, "Z": z, "CZ": c * lay.depth + z, "ZC": z * (lay.channels or 1) + c}[order]
            page = series.pages[at]
            if page is None:
                raise ValueError(f"{url}: the file holds no page for channel {c}, z plane {z}")
            a = page.asarray()
            if a.shape != (lay.height, lay.width) or a.dtype != lay.dtype:
                raise ValueError(f"{url}: page {at} decodes as {a.dtype} {a.shape}, but the series says "
                                 f"{lay.dtype} ({lay.height}, {lay.width})")
            planes.append(a)
    return lay, planes


class _Crops:
    """The crops of the chosen rows, one slot each, along z. `of` are the images the masks of `urls` belong to
    (params.mask_of), or None when `urls` are the crops themselves."""

    def __init__(self, io: IO, urls: list[str], of: list[str] | None, canvas: tuple[int, int] | None):
        self._io, self._urls, self._of = io, urls, of
        self._last: tuple[int, _Layout] | None = None       # the slot whose file was checked last, and its layout
        self._planes: dict[tuple[int, int, int], np.ndarray] = {}      # (slot, channel, z) -> plane, of that slot
        own = _crop(io, urls[0])[0]
        self._first = first = own if of is None else _crop(io, of[0])[0]       # what every slot must agree with
        self._mask = None if of is None else own.dtype
        self._check(0, own, first)
        if canvas is None:
            if len(urls) > 1:
                raise ValueError(self._canvas_needed())
            canvas = (own.height, own.width)
        self._canvas = canvas
        self._fits(urls[0], own)
        channels = None if of is not None else first.channels
        self.axes = "zyx" if channels is None else "czyx"
        self.shape = (*(() if channels is None else (channels,)), len(urls) * first.depth, *canvas)
        self.dtype = own.dtype
        self.voxel_size_nm = first.voxel_size_nm
        self.access = "plane"       # a plane is one page of its file; the file is fetched whole, once

    def _canvas_needed(self) -> str:
        n, own = len(self._urls), "masks" if self._of is not None else "crops"
        start = (f"{n} rows are chosen (first {self._urls[0]}, last {self._urls[-1]}) and params.canvas is "
                 "missing: [height, width] of the slot every row gets, its file at the origin and 0 beyond it. ")
        end = (" To read a crop at its own shape, without fill, choose one row with params.rows (a cell of "
               "params.column, or of the column of the other array of the pair), one binding entry per crop.")
        if n > MEASURED:
            lay = _crop(self._io, self._urls[0])[0]
            return (start + f"The files are measured for up to {MEASURED} rows only (each costs two requests "
                    f"and is fetched whole); the first is {lay.height} x {lay.width}. Choose fewer rows with "
                    "params.rows and params.drop to have their canvas named here, or give a canvas: a file "
                    "larger than it raises when it is read and names itself." + end)
        sizes = [(lay.height, lay.width) for lay in (_crop(self._io, u)[0] for u in self._urls)]
        hs, ws = [s[0] for s in sizes], [s[1] for s in sizes]
        return (start + f"Their {own}, by their headers, are {min(hs)} to {max(hs)} high and {min(ws)} to "
                f"{max(ws)} wide ({len(set(sizes))} different shapes): give canvas: [{max(hs)}, {max(ws)}], on "
                "this array and on the array paired with it." + end)

    def _fits(self, url: str, lay: _Layout) -> None:
        if lay.height > self._canvas[0] or lay.width > self._canvas[1]:
            raise ValueError(f"{url}: {lay.height} x {lay.width} does not fit params.canvas {list(self._canvas)} "
                             f"(height, width): nothing is cropped. Give a canvas of at least "
                             f"[{max(lay.height, self._canvas[0])}, {max(lay.width, self._canvas[1])}], or leave "
                             "the row out with params.drop, on this array and on the array paired with it")

    def _check(self, k: int, own: _Layout, image: _Layout) -> None:
        """A slot's files against the first slot's: the crop's channels, depth and dtype, and for a mask its
        one plane on its crop's height and width."""
        first, url = self._first, self._urls[k] if self._of is None else self._of[k]
        if (image.channels, image.depth, image.dtype) != (first.channels, first.depth, first.dtype):
            raise ValueError(f"{url}: {image.said()} differs from the first row's crop ({first.said()}) in "
                             "channels, z planes or dtype, which the crops of one array share (height and width "
                             "may differ). Leave its row out with params.drop, on this array and on the array "
                             "paired with it, and bind it as an array of its own with params.rows")
        if self._of is None:
            return
        if own.channels is not None or own.depth != 1 or own.dtype.kind not in "uib":
            raise ValueError(f"{self._urls[k]}: {own.said()} is no one-plane mask of whole numbers, which "
                             "params.mask_of is for: a file with z planes of its own is bound without params.mask_of")
        if own.dtype != self._mask:
            raise ValueError(f"{self._urls[k]}: {own.dtype} differs from the first row's mask ({self._mask}); "
                             "leave its row out with params.drop and bind it as an array of its own")
        if (own.height, own.width) != (image.height, image.width):
            raise ValueError(f"{self._urls[k]}: the mask is {own.height} x {own.width}, but the crop its row "
                             f"names in the params.mask_of column, {url}, is {image.height} x {image.width}: they "
                             "are not on one grid")

    def _plane(self, k: int, c: int, z: int) -> np.ndarray:
        """Plane (c, z) of slot k on the canvas; a mask's one plane for every z of its crop."""
        if self._last is None or self._last[0] != k:
            own = _crop(self._io, self._urls[k])[0]
            self._check(k, own, own if self._of is None else _crop(self._io, self._of[k])[0])
            self._fits(self._urls[k], own)
            self._last, self._planes = (k, own), {}
        key = (k, c, 0 if self._of is not None else z)
        if key not in self._planes:
            a = _crop(self._io, self._urls[k], [key[1:]])[1][0]
            if a.shape != self._canvas:
                full = np.zeros(self._canvas, self.dtype)
                full[:a.shape[0], :a.shape[1]] = a
                a = full
            self._planes[key] = a
        return self._planes[key]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = {a: region.get(a, slice(None)) for a in self.axes}
        size = dict(zip(self.axes, self.shape))
        picked = {a: range(size[a])[sel[a]] if isinstance(sel[a], slice) else [range(size[a])[sel[a]]]
                  for a in ("c", "z") if a in sel}      # IndexError when an index is out of range, like numpy
        cs, zs = picked.get("c", [0]), picked["z"]
        yx = (sel["y"], sel["x"])
        depth = self._first.depth
        out = np.empty((len(cs), len(zs), *np.empty(self.shape[-2:], bool)[yx].shape), self.dtype)
        for j, z in enumerate(zs):
            for i, c in enumerate(cs):
                out[i, j] = self._plane(z // depth, c, z % depth)[yx]
        if not isinstance(sel["z"], slice):
            out = out[:, 0]
        if "c" not in sel or not isinstance(sel["c"], slice):
            out = out[0]
        return out


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1:
        raise ValueError(f"exactly one url is needed, the tab-separated file list, got {len(src.urls)}")
    count, canvas = p.get("count"), p.get("canvas")
    if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 1):
        raise ValueError(f"params.count must be a whole number above 0, got {count!r}")
    if canvas is not None and not (isinstance(canvas, list) and len(canvas) == 2 and all(
            isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in canvas)):
        raise ValueError(f"params.canvas must be [height, width], two whole numbers above 0, got {canvas!r}")
    t = _table(io, src.urls[0])
    at = _column(t, p.get("column"), "column")
    on = None if p.get("mask_of") is None else _column(t, p["mask_of"], "mask_of")
    column = t.header[at]
    if on == at:
        raise ValueError(f"params.mask_of names the column of the crops the masks belong to, not the column {column!r} "
                         f"of the masks themselves; the list's columns are {_offers(t)}")
    rows = _chosen(t, p.get("rows"), p.get("drop"))
    if count is not None and count != len(rows):
        raise ValueError(f"params.count is {count}, but the list gives {len(rows)} rows (params.rows "
                         f"{p.get('rows')!r}, params.drop {p.get('drop')!r}; first {rows[0][at]!r}, last "
                         f"{rows[-1][at]!r}); the list has changed, or the count is another array's")
    seen: dict[str, int] = {}
    for n, r in enumerate(rows):
        if seen.setdefault(r[at], n) != n:
            other = [f"{h!r} ({rows[seen[r[at]]][i]!r} and {r[i]!r})" for i, h in enumerate(t.header)
                     if rows[seen[r[at]]][i] != r[i]]
            raise ValueError(f"two rows of {t.url} name {r[at]!r} in column {column!r}, and a file is one slot. "
                             f"They differ in column {', '.join(other) or '(none)'}: keep one of them with params.rows")
    root = _root(t.url, p.get("root"))
    urls = [_file(root, r[at], t, column) for r in rows]
    of = None if on is None else [_file(root, r[on], t, t.header[on]) for r in rows]
    return _Crops(io, urls, of, None if canvas is None else (canvas[0], canvas[1]))
