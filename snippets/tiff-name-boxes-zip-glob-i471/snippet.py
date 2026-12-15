"""Bounding boxes that a set of image files carries in its file names, `<stem>[n, n, n, n].<ext>`, one box and one
file per image, rasterised as filled rectangles: one z plane per file, 1 inside the box and 0 outside.

The files are zip members or the files of an HTTP directory, chosen by glob (`[` opens a character class in a
glob, so a url that names one file writes its bracket `[[]`). Everything the label needs is in the listing: the
stem says which image a box belongs to and the four numbers are its edges, in the order `params.order` names, the
upper ones inside the box or one past it as `params.inclusive` says. The grid is `params.shape`, and then no file
is read at all; without it the grid is the size each file's own TIFF header states (the first file's at open, a
plane's own when it is read), for files that are copies of the image with the box drawn in. Planes are ordered by
the url up to the bracket, so plane k belongs to the k-th image of a reader that orders `<stem>.<ext>` by the url
without its extension.
"""
import re
from itertools import permutations

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

EDGES = ("y_min", "y_max", "x_min", "x_max")
# the file name: a stem, four whole numbers in one pair of square brackets, an extension
NAME = re.compile(r"(?P<stem>.+)\[\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]\.[^.\[\]]+")
SHOWN = 5       # names an error quotes

Numbers = tuple[int, int, int, int]
Grid = tuple[int, int]                      # (Y, X)
Box = tuple[int, int, int, int]             # rows [y0, y1), columns [x0, x1)


def _some(names: list[str]) -> str:
    return f"{names[:SHOWN]}" + (f" and {len(names) - SHOWN} more" if len(names) > SHOWN else "")


def _name(url: str) -> tuple[str, str]:
    """(the url up to the file name, the file name) of a plain url or a `<zip>::<member>` url."""
    name = url.rpartition("::")[2].rpartition("/")[2]
    return url[:len(url) - len(name)], name


def _parse(urls: list[str]) -> list[tuple[str, str, Numbers]]:
    """(sort key, url, the four numbers) of every file, ordered by the key: the url up to the bracket."""
    files, unread = [], []
    for url in urls:
        prefix, name = _name(url)
        m = NAME.fullmatch(name)
        if m is None:
            unread.append(name)
            continue
        files.append((prefix + m["stem"], url, tuple(int(m[i]) for i in range(2, 6))))
    if unread:
        raise ValueError(f"{len(unread)} of {len(urls)} file names are not '<stem>[n, n, n, n].<ext>' (four whole "
                         f"numbers in square brackets before the extension): {_some(unread)}; narrow the urls to the "
                         "files that carry a box")
    files.sort()
    keys = [k for k, _, _ in files]
    if twice := sorted({_name(u)[1] for k, u, _ in files if keys.count(k) > 1}):
        raise ValueError(f"{len(twice)} file names share a stem with another: {_some(twice)}; this snippet reads "
                         "one box per image, one plane per stem")
    return files


def _box(numbers: Numbers, order: tuple[str, ...], inclusive: bool, grid: Grid) -> Box | None:
    """The pixels a name's numbers stand for, or None when they are no box inside the grid in that order."""
    edge = dict(zip(order, numbers))
    y0, y1, x0, x1 = edge["y_min"], edge["y_max"] + inclusive, edge["x_min"], edge["x_max"] + inclusive
    return (y0, y1, x0, x1) if y0 < y1 <= grid[0] and x0 < x1 <= grid[1] else None


def _offer(files: list[tuple[str, str, Numbers]], grid: Grid) -> str:
    """What the names say, for an error: the ranges of the four numbers and the orders they can be read in."""
    numbers = [n for _, _, n in files]
    ranges = ", ".join(f"{min(n[i] for n in numbers)}..{max(n[i] for n in numbers)}" for i in range(4))
    fits = {inclusive: [list(order) for order in permutations(EDGES)
                        if all(_box(n, order, inclusive, grid) for n in numbers)] for inclusive in (True, False)}
    return (f"The {len(files)} names (the first: {_name(files[0][1])[1]!r}) hold numbers in the ranges {ranges}, "
            f"on a grid of {grid[0]} rows (y) and {grid[1]} columns (x). Orders in which every name is a box of "
            f"at least one pixel inside the grid: with inclusive true {fits[True] or 'none'}; with inclusive "
            f"false {fits[False] or 'none'}. The names cannot tell inclusive true from false where both fit: "
            "compare one file's numbers with the box as it is drawn or documented")


def _header(io: IO, url: str) -> Grid:
    """(Y, X) of a single-image TIFF, from its header; a deflated zip member is staged whole for it."""
    try:
        source = io.open(url)
    except NeedsFetch:
        source = io.fetch(url)
    try:
        with tifffile.TiffFile(source) as tif:
            s = tif.series[0]
            if len(tif.series) != 1 or s.axes not in ("YX", "YXS"):
                raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)} in {len(tif.series)} series, "
                                 "not one YX or YXS image; set params.shape to the [rows, columns] of the image "
                                 "the boxes were drawn on")
            return int(s.shape[0]), int(s.shape[1])
    except tifffile.TiffFileError as e:
        raise ValueError(f"{url}: not a TIFF ({e}), so it states no grid this snippet reads; set params.shape to "
                         "the [rows, columns] of the image the boxes were drawn on") from None


class _Boxes:
    """One plane per file, uint8: 1 inside the file's box, 0 outside. Axes zyx, or yx for a single file."""

    def __init__(self, io: IO, urls: list[str], boxes: list[Box], grid: Grid, stated: bool):
        self._io, self._urls, self._boxes, self._grid = io, urls, boxes, grid
        self._seen = set() if stated else {0}       # planes whose own header gave the grid (none when it is stated)
        self._stated = stated
        many = len(urls) > 1
        self.axes = "zyx" if many else "yx"
        self.shape = ((len(urls),) if many else ()) + grid
        self.dtype = np.dtype("uint8")
        self.access = "plane"           # a whole plane costs no more than a part of it
        self.voxel_size_nm = None       # a file name states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = region.get("y", slice(None)), region.get("x", slice(None))
        if "z" not in self.axes:
            return self._plane(0, inner)
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k, inner) for k in range(len(self._urls))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._grid, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._urls))[z], inner)     # IndexError when out of range, like numpy

    def _plane(self, k: int, inner: tuple[int | slice, int | slice]) -> np.ndarray:
        """The part of plane k that `inner` (y, x) asks for; only that part is made."""
        if not self._stated and k not in self._seen:
            if (grid := _header(self._io, self._urls[k])) != self._grid:
                raise ValueError(f"{self._urls[k]}: its TIFF is {grid[0]} x {grid[1]} (rows x columns), not the "
                                 f"first file's {self._grid[0]} x {self._grid[1]}; all files of one array must "
                                 "agree, bind the others as another array")
            self._seen.add(k)
        y0, y1, x0, x1 = self._boxes[k]
        rows, columns = np.arange(self._grid[0])[inner[0]], np.arange(self._grid[1])[inner[1]]
        return np.logical_and.outer((rows >= y0) & (rows < y1), (columns >= x0) & (columns < x1)).astype(self.dtype)


def _expand(urls: tuple[str, ...], io: IO) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) becomes its matching files; other urls pass through."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError("the urls match no file")
    if len(set(out)) != len(out):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return out


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def open_array(src: Source, io: IO) -> Array:
    order, inclusive, shape = (src.params.get(k) for k in ("order", "inclusive", "shape"))
    if shape is not None and not (isinstance(shape, list) and len(shape) == 2 and all(_whole(n) and n > 0
                                                                                      for n in shape)):
        raise ValueError(f"params.shape must be [rows, columns] of the image the boxes were drawn on, two whole "
                         f"numbers > 0, got {shape!r}")
    files = _parse(_expand(src.urls, io))
    grid = (shape[0], shape[1]) if shape is not None else _header(io, files[0][1])
    if not (isinstance(order, list) and sorted(map(str, order)) == sorted(EDGES)) or not isinstance(inclusive, bool):
        raise ValueError(f"set params.order to the names {', '.join(EDGES)} in the order the four numbers stand "
                         f"in a file name, and params.inclusive to true when y_max and x_max are the last row and "
                         f"column inside the box, false when they are the first past it; got order {order!r}, "
                         f"inclusive {inclusive!r}. {_offer(files, grid)}")
    boxes = [_box(numbers, tuple(order), inclusive, grid) for _, _, numbers in files]
    if misfits := [_name(url)[1] for (_, url, _), box in zip(files, boxes) if box is None]:
        raise ValueError(f"{len(misfits)} of {len(files)} names are no box of at least one pixel inside the grid "
                         f"with order {order}, inclusive {inclusive}: {_some(misfits)}. {_offer(files, grid)}")
    return _Boxes(io, [url for _, url, _ in files], boxes, grid, shape is not None)
