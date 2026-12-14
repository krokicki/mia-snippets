"""3D grey TIFF volumes (multi-page, one page per z plane) named by the rows of a CSV manifest, one file per row,
read as one `zyx` array.

The one url is the manifest. `params.column` is the CSV column that holds each file's name and `params.files` the
file's path beside the manifest with `{name}` in it (`single_cell/struc_raw/{name}.tiff`), so no directory listing
is needed. `where` keeps the rows whose cells have the given values. The rows are ordered by name.

An array has one shape and the files differ in depth, height and width, so every file gets a slot of
`params.canvas` (depth, height, width) and the slots follow each other along z: plane p of the k-th file is z =
k * depth + p, with the file's pixels unchanged at the top left of the plane, and everything of a slot beyond its
file is 0. With `params.depths` (the depth of every file, in the order of the names) a slot is as deep as its
file, so that no plane is fill only. Nothing is cropped or resampled. One selected row needs no canvas: the array
is then that file as it is. Several rows without a canvas raise an error that names the canvas that holds them
and their depths, measured from the files.

Files are read by range (`io.open`): the first block of a file gives its shape and dtype, a plane costs the
blocks its page and the page's IFD lie in. `open_array` reads the manifest and the header of the first file.
"""
import csv
import json
import re
from pathlib import Path
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = re.compile(r"[A-Za-z0-9._~-]+")      # characters that stand for themselves in a url path
PLACEHOLDER = "{name}"
LISTED = 12                                 # how many names or cell values an error lists
Shape = tuple[int, int, int]                # depth, height, width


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


def _some(values: list[str]) -> str:
    """The first few of a sorted list, for an error message."""
    return f"{values[:LISTED]}" + (f" and {len(values) - LISTED} more" if len(values) > LISTED else "")


def _select(rows: list[dict[str, str]], url: str, column: str, where: dict[str, list[str]],
            count: int | None) -> list[str]:
    """The names of the array's files, ordered by name."""
    known = list(rows[0]) if rows else []
    for c in [column, *where]:
        if c not in known:
            raise ValueError(f"{url}: no column {c!r}; the manifest's columns are {known}")
    for c, values in where.items():
        offered = sorted({row[c] for row in rows})
        if not set(values) & set(offered):
            raise ValueError(f"{url}: no row has {values} in column {c!r} (params.where); the column holds "
                             f"{len(offered)} different values: {_some(offered)}")
    names = sorted(row[column] for row in rows if all(row[c] in values for c, values in where.items()))
    for name in names:
        if not NAME.fullmatch(name) or name in (".", ".."):
            raise ValueError(f"{url}: column {column!r} holds {name!r}; a file name may hold letters, digits and "
                             "._~- only (this snippet does not percent-encode)")
    if len(set(names)) != len(names):
        raise ValueError(f"{url}: column {column!r} names a file twice among the selected rows")
    if not names:
        raise ValueError(f"{url}: no row is selected by all of params.where {where} together")
    if count is not None and len(names) != count:
        raise ValueError(f"{url}: {len(names)} rows are selected, not params.count {count}: the manifest changed, "
                         "or the binding is wrong")
    return names


def _zyx(tif: tifffile.TiffFile, url: str) -> tuple[Shape, np.dtype]:
    """(depth, height, width) and dtype of the file's one grey volume.

    A file written by tifffile ('shaped') states its shape in the first page's description, so the first IFD is
    enough; its other IFDs may lie at the end of the file. Any other file is asked for its series, which reads
    every IFD. `_pages` checks either answer against the series before a pixel is returned."""
    page = tif.pages.first
    shape, axes = None, None
    try:
        meta = json.loads(page.shaped_description or "")
    except ValueError:
        meta = None
    if isinstance(meta, dict) and isinstance(meta.get("shape"), list) and all(
            isinstance(n, int) and not isinstance(n, bool) for n in meta["shape"]):
        shape, axes = tuple(meta["shape"]), meta.get("axes")
        axes = axes if isinstance(axes, str) and len(axes) == len(shape) else None
    else:
        series = tif.series[0]
        shape, axes = tuple(int(n) for n in series.shape), series.axes
        if len(tif.series) != 1:
            raise ValueError(f"{url}: {len(tif.series)} series, the first {axes} {shape}; this snippet reads files "
                             "that hold one volume")
    lead = "" if axes is None else axes[:-2]
    grey = page.samplesperpixel == 1 and tuple(page.shape) == shape[-2:]
    if not (len(shape) in (2, 3) and grey and min(shape) > 0 and lead in ("", "Z", "Q", "I")
            and (axes is None or axes[-2:] == "YX")):
        raise ValueError(f"{url}: shape {shape}, axes {axes or 'not named'}, pages of {tuple(page.shape)} with "
                         f"{page.samplesperpixel} samples; this snippet reads one grey volume per file, pages of "
                         "(height, width) along one axis that is z or has no name (tifffile's Q or I)")
    return (shape[0] if len(shape) == 3 else 1, shape[-2], shape[-1]), np.dtype(page.dtype)


def _parsed(source: BinaryIO | Path, url: str) -> tuple[tifffile.TiffFile, Shape, np.dtype]:
    tif = tifffile.TiffFile(source)
    try:
        return tif, *_zyx(tif, url)
    except BaseException:
        tif.close()
        raise


def _open(io: IO, url: str) -> tuple[tifffile.TiffFile, Shape, np.dtype]:
    """The file, by range where the host allows it and staged whole otherwise, with what its header says."""
    try:
        return _parsed(io.open(url), url)
    except NeedsFetch:
        return _parsed(io.fetch(url), url)


def _measure(io: IO, urls: list[str]) -> list[Shape]:
    """(depth, height, width) of every file, from the header of each."""
    shapes = []
    for url in urls:
        tif, zyx, _ = _open(io, url)
        tif.close()
        shapes.append(zyx)
    return shapes


class _Volumes:
    access = "plane"            # a page is one strip set: a region of a plane costs the plane
    voxel_size_nm = None        # the manifest has none and the files' resolution tags are 1 with no unit
    axes = "zyx"

    def __init__(self, io: IO, urls: list[str], canvas: Shape | None, depths: list[int] | None):
        self._io, self._urls, self._depths = io, urls, depths
        self._last: tuple[int, np.ndarray] | None = None        # the last plane built
        tif, zyx, self.dtype = _open(io, urls[0])               # header only: no pixel is decoded at open
        self._held: tuple[int, tifffile.TiffFile, Shape, list | None] = (0, tif, zyx, None)     # the open file
        self._canvas = zyx if canvas is None else canvas
        self._fits(0, zyx)
        slots = depths if depths is not None else [self._canvas[0]] * len(urls)
        self._starts = np.cumsum([0, *slots])                   # the first z plane of every slot, and the end
        self.shape = (int(self._starts[-1]), self._canvas[1], self._canvas[2])

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        yx = (region.get("y", slice(None)), region.get("x", slice(None)))
        sel = region.get("z", slice(None))
        if not isinstance(sel, slice):
            return self._plane(range(self.shape[0])[sel])[yx]       # IndexError when out of range, like numpy
        planes = [self._plane(z)[yx] for z in range(self.shape[0])[sel]]
        if not planes:
            return np.empty((0, *np.empty(self.shape[1:], bool)[yx].shape), self.dtype)
        return np.stack(planes)

    def _fits(self, k: int, zyx: Shape) -> None:
        if self._depths is not None and zyx[0] != self._depths[k]:
            raise ValueError(f"{self._urls[k]}: the file is {zyx[0]} planes deep, params.depths gives {self._depths[k]} "
                             f"for it (entry {k}, counted from 0): the depths are those of the selected files in the "
                             "order of their names (leave canvas out once: the error then lists them)")
        if any(n > m for n, m in zip(zyx, self._canvas)):
            raise ValueError(f"{self._urls[k]}: the file is {list(zyx)} (depth, height, width), larger than "
                             f"params.canvas {list(self._canvas)}; nothing is cropped, so give a canvas that "
                             "holds the largest file of the array (leave canvas out once: the error then names "
                             "it, measured from every selected file)")

    def _file(self, k: int) -> tuple[tifffile.TiffFile, Shape]:
        """File k, open, its shape checked against the canvas and its dtype against the first file's."""
        if self._held[0] != k:
            tif, zyx, dtype = _open(self._io, self._urls[k])
            try:
                if dtype != self.dtype:
                    raise ValueError(f"{self._urls[k]}: dtype {dtype} differs from the first file's {self.dtype}; "
                                     "all files of one array must have one dtype (divide them with params.where)")
                self._fits(k, zyx)
            except BaseException:
                tif.close()
                raise
            self._held[1].close()
            self._held = (k, tif, zyx, None)
        return self._held[1], self._held[2]

    def _pages(self, k: int) -> list:
        """The pages of file k in z order, once tifffile's own reading of the file agrees with the header."""
        tif, zyx = self._file(k)
        if self._held[3] is None:
            series = tif.series[0]
            got = tuple(int(n) for n in series.shape)
            pages = list(series.pages)
            if (len(tif.series) != 1 or got not in (zyx, zyx[1:]) or series.dtype != self.dtype
                    or len(pages) != zyx[0] or any(p is None for p in pages)):
                raise ValueError(f"{self._urls[k]}: the header says {list(zyx)} {self.dtype} (depth, height, "
                                 f"width), but tifffile finds {len(tif.series)} series, the first {series.axes} "
                                 f"{got} {series.dtype} in {len(pages)} pages; this snippet reads one page per "
                                 "z plane")
            self._held = (*self._held[:3], pages)
        return self._held[3]

    def _plane(self, z: int) -> np.ndarray:
        """Plane z of the array: (height, width) of the canvas, the file's plane at its top left, 0 elsewhere.
        Slot k is the planes from _starts[k] up to _starts[k + 1]."""
        if self._last is not None and self._last[0] == z:
            return self._last[1]
        k = int(np.searchsorted(self._starts, z, side="right")) - 1
        p = z - int(self._starts[k])
        plane = np.zeros(self._canvas[1:], self.dtype)
        (depth, h, w) = self._file(k)[1]
        if p < depth:                                   # beyond the file's depth the slot is fill
            a = np.asarray(self._pages(k)[p].asarray())
            if a.shape != (h, w) or a.dtype != self.dtype:
                raise ValueError(f"{self._urls[k]}: page {p} decodes as {a.shape} {a.dtype}, not the "
                                 f"{(h, w)} {self.dtype} of the file's header")
            plane[:h, :w] = a
        self._last = (z, plane)
        return plane


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _canvas(value: object) -> Shape | None:
    if value is None:
        return None
    if not (isinstance(value, list) and len(value) == 3 and all(_whole(v) for v in value)):
        raise ValueError("params.canvas must be [depth, height, width], three positive whole numbers, got "
                         f"{value!r}")
    return value[0], value[1], value[2]


def _column(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"params.column must be the name of a CSV column, got {value!r}")
    return value


def _where(value: object) -> dict[str, list[str]]:
    """params.where as {column: the values a row's cell may have}."""
    out: dict[str, list[str]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for column, wanted in value.items():
            values = wanted if isinstance(wanted, list) else [wanted]
            if not (isinstance(column, str) and values and all(isinstance(v, str) for v in values)):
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
                         f"e.g. 'volumes/{PLACEHOLDER}.tiff' (letters, digits and ._~-/ only, no '..'), got "
                         f"{value!r}")
    return str(value)


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    if len(src.urls) != 1 or "::" in src.urls[0] or "/" not in src.urls[0]:
        raise ValueError(f"this snippet takes one plain url, the CSV manifest; got {list(src.urls)}")
    url = src.urls[0]
    column, template, canvas = _column(p.get("column")), _template(p.get("files")), _canvas(p.get("canvas"))
    count, depths = p.get("count"), p.get("depths")
    if count is not None and not _whole(count):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    rows = _rows(io.fetch(url).read_text(encoding="utf-8-sig"), url)
    names = _select(rows, url, column, _where(p.get("where")), count)
    folder = url[:url.rindex("/") + 1]
    urls = [folder + template.replace(PLACEHOLDER, name) for name in names]
    if depths is not None:
        if canvas is None or not (isinstance(depths, list) and len(depths) == len(urls)
                                  and all(_whole(d) and d <= canvas[0] for d in depths)):
            raise ValueError(f"params.depths goes with params.canvas and must give the depth of each of the "
                             f"{len(urls)} selected files in the order of their names, whole numbers from 1 to the "
                             f"canvas depth; got {len(depths) if isinstance(depths, list) else depths!r} entries "
                             f"with canvas {p.get('canvas')!r} (leave canvas out once: the error then lists them)")
    if canvas is None and len(urls) > 1:
        shapes = _measure(io, urls)
        largest, smallest = ([f(s[i] for s in shapes) for i in range(3)] for f in (max, min))
        raise ValueError(f"{url}: {len(names)} rows are selected ({_some(names)}) and params.canvas is missing. "
                         f"Their files, by their headers, are {smallest} to {largest} (depth, height, width, each "
                         f"the smallest and the largest among them): give canvas: {largest} to read them as one "
                         f"array, or select one row (where: {{{column}: <name>}}) to read one file at its own "
                         f"shape. With the canvas, depths: {[s[0] for s in shapes]} (the files' depths in the "
                         "order of their names) leaves no plane that is fill only")
    return _Volumes(io, urls, canvas, depths)
