"""A label only: cell outlines kept one per text file in a zip, each the traced boundary of one cell, filled on the
grid of the cell's image, one image per z plane.

The one url is the zip of outline files. A file is named `<prefix><n>.txt` (`CellCoordinates/JH01-003-ab-1.txt`,
`... -2.txt`, ...): `<prefix>` names an image's cells and `<n>` numbers them. Its first line is the header
`x<TAB>y`, and every further line one pair of whole numbers: the pixels of the cell's closed boundary in order,
each a neighbour of the one before (a step of at most one pixel along x and y), the last next to the first.

The images lie elsewhere (another zip) under names no rule derives from the prefixes, so `params.pairs` lists
them: one `{image: <url of the TIFF>, outlines: <prefix>}` per z plane, in the order of the image array's planes.

x counts columns from the left edge, the first being 1: column = x - 1. y counts rows from an edge, the first
being 0: from the bottom with `params.origin` `bottom-left` (the default, row = height - 1 - y), which is how
the files this was written for were found to lie on their images, or from the top with `top-left` (row = y).

A pixel holds the 1-based rank of its cell's `<n>` among the files of its image's prefix (1..N in numeric order of
`<n>`), and 0 where no cell was traced. A cell is the pixels of its trace and every pixel the trace encloses.

A trace that leaves the image raises, since outlines paired with the wrong image do; `params.outside` `clip` draws
the part inside instead, for traces that pass an edge by a few pixels.

`open_array` fetches the zip whole (annotation text) and reads every outline of the pairs and the first image's
TIFF header, which gives the grid; no pixel is decoded. `read` draws only the cells that reach into the region it
is asked for, and reads the header of each plane's image once to check that the image has the grid's size.
"""
import difflib
import re
import zipfile
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MAX_IDS = 65535                             # uint16 ids
SHOWN = 12                                  # how many names an error lists of a longer set
ORIGINS = ("bottom-left", "top-left")
OUTSIDE = ("error", "clip")
_NUMBERED = re.compile(r"(.*?)(\d+)\.txt")  # <prefix><n>.txt: the prefix is all that stands before the last number

Cell = tuple[int, np.ndarray, np.ndarray]   # id, rows, columns of the trace (pixels of the image)
Span = tuple[int, int, int | slice]         # first index, one past the last, the index within that run


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated zip member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _some(items: list, limit: int = SHOWN) -> str:
    """A list as an error shows it: whole, or its first `limit` entries and how many there are."""
    return repr(items) if len(items) <= limit else f"{items[:limit]!r} ... ({len(items)} in all)"


def _span(index: int | slice, n: int) -> Span:
    """An index into an axis of length n as the run [lo, hi) it reaches and the index within that run."""
    if not isinstance(index, slice):
        i = range(n)[index]                 # IndexError when out of range, like numpy
        return i, i + 1, 0
    r = range(n)[index]
    if not len(r):
        return 0, 0, slice(0, 0)
    lo = min(r[0], r[-1])
    return lo, max(r[0], r[-1]) + 1, slice(r.start - lo, r.stop - lo if r.step > 0 else None, r.step)


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(Y, X) of the first page of the TIFF at `url`, from its tags; no pixel is decoded."""
    with _file(io, url) as fh:
        try:
            with tifffile.TiffFile(fh) as tif:
                page = tif.pages[0]
                return int(page.imagelength), int(page.imagewidth)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url} is not a TIFF ({e}); the image of a pair must be the TIFF its outlines were "
                             "traced on, whose size gives the grid they are drawn on") from None


def _trace(text: str, at: str) -> np.ndarray:
    """The (x, y) pairs of one outline file as an (n, 2) integer array, after checking that the file is a traced
    boundary: the header `x y`, whole numbers, steps of at most one pixel, closed."""
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    fields = [line.split() for line in lines]
    if not fields or fields[0] != ["x", "y"]:
        first = lines[0][:60] if lines else ""
        cause = ""
        if len(first.split()) == 2 and re.fullmatch(r"[-+0-9.eE\s]+", first):
            cause = (" This file has no header and starts with numbers: the zip's other convention, cell-centred "
                     "coordinates with fractions and negative values (3.03.1.1.txt), which lie on no image's "
                     "pixels and cannot be drawn.")
        raise ValueError(f"{at}: the first line is {first!r}, not the header 'x<TAB>y' of a boundary traced in "
                         f"pixels of an image.{cause}")
    for number, pair in enumerate(fields[1:], 2):
        if len(pair) != 2 or not all(v.isascii() and v.isdigit() for v in pair):
            raise ValueError(f"{at} line {number}: {lines[number - 1][:60]!r} is not a pair of whole numbers "
                             "'x<TAB>y', a pixel of the image; fractions and negative values are not pixels")
    if len(fields) < 2:
        raise ValueError(f"{at}: the header is followed by no (x, y) pair")
    xy = np.array([[int(x), int(y)] for x, y in fields[1:]], np.int64)
    steps = np.abs(xy - np.roll(xy, 1, axis=0)).max(axis=1)     # steps[i]: from the point before i; [0] closes it
    if steps.max() > 1:
        i = int(np.argmax(steps > 1))
        what = (f"the last point {tuple(xy[-1].tolist())} is not next to the first {tuple(xy[0].tolist())}: the "
                "outline is not closed" if i == 0 else
                f"line {i + 2} {tuple(xy[i].tolist())} is {int(steps[i])} pixels from the line before "
                f"{tuple(xy[i - 1].tolist())}")
        raise ValueError(f"{at}: {what}; this reads a boundary traced pixel by pixel (each point at most one pixel "
                         "from the one before along x and y, the last next to the first), and draws no line "
                         "between points that are further apart")
    return xy


def _area(rows: np.ndarray, cols: np.ndarray) -> float:
    """The area the trace's polygon encloses (through pixel centres): what orders overlapping cells."""
    return abs(float(np.dot(cols, np.roll(rows, -1)) - np.dot(rows, np.roll(cols, -1)))) / 2


def _fill(rows: np.ndarray, cols: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Which pixels of rows y0..y1, columns x0..x1 are the cell's: on the closed trace, or enclosed by it (a
    nonzero winding number).

    Every step of the trace that changes row crosses one row's line, taken half-open: the row of its upper
    endpoint, at that endpoint's column. A pixel's winding number is the signed count of the crossings in its
    row that lie right of it, which is exact for every pixel that is not on the trace; those are set besides."""
    to_rows, to_cols = np.roll(rows, -1), np.roll(cols, -1)
    cross = to_rows != rows
    row = np.minimum(rows, to_rows)[cross]
    col = np.where(rows < to_rows, cols, to_cols)[cross]
    sign = np.where(to_rows > rows, 1, -1)[cross]
    keep = (row >= y0) & (row < y1) & (col > x0)        # a crossing at or left of x0 is right of no pixel here
    count = np.zeros((y1 - y0, x1 - x0), np.int32)
    # a crossing at column c is right of the pixels 0..c-1; one beyond the region is right of all of its row
    np.add.at(count, (row[keep] - y0, np.minimum(col[keep], x1) - 1 - x0), sign[keep])
    mask = np.cumsum(count[:, ::-1], axis=1)[:, ::-1] != 0
    on = (rows >= y0) & (rows < y1) & (cols >= x0) & (cols < x1)
    mask[rows[on] - y0, cols[on] - x0] = True
    return mask


class _Labels:
    axes = "zyx"                # z is there for one image too: a stack of separate images, as its raw reader has it
    voxel_size_nm = None        # the outline files state no pixel size
    access = "plane"            # a region costs its plane's image header, whatever its size

    def __init__(self, io: IO, images: list[str], yx: tuple[int, int], planes: list[list[Cell]]):
        self._io, self._images, self._yx, self._planes = io, images, yx, planes
        self._sized = {0}               # the planes whose image was found to have the grid's size
        self.shape = (len(images), *yx)
        self.dtype = np.dtype("uint16")

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y0, y1, ly = _span(region.get("y", slice(None)), self._yx[0])
        x0, x1, lx = _span(region.get("x", slice(None)), self._yx[1])
        n = len(self._images)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._draw(range(n)[z], y0, y1, x0, x1)[ly, lx]      # IndexError when out of range, like numpy
        planes = [self._draw(k, y0, y1, x0, x1)[ly, lx] for k in range(n)[z]]
        if planes:
            return np.stack(planes)
        blank = np.zeros((y1 - y0, x1 - x0), self.dtype)[ly, lx]         # an empty z range, as numpy
        return np.empty((0, *blank.shape), self.dtype)

    def _draw(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1, columns x0..x1 of plane k: only the cells that reach into them are drawn."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        if not out.size:
            return out
        if k not in self._sized:        # the coordinates are pixels of their own image
            yx = _grid(self._io, self._images[k])
            if yx != self._yx:
                raise ValueError(f"{self._images[k]} is {yx} (y, x), the first image {self._images[0]} is "
                                 f"{self._yx}; all images of one array must have one size")
            self._sized.add(k)
        for number, rows, cols in self._planes[k]:
            a0, a1 = max(int(rows.min()), y0), min(int(rows.max()) + 1, y1)
            b0, b1 = max(int(cols.min()), x0), min(int(cols.max()) + 1, x1)
            if a0 < a1 and b0 < b1:
                out[a0 - y0:a1 - y0, b0 - x0:b1 - x0][_fill(rows, cols, a0, a1, b0, b1)] = number
        return out


def _prefixes(names: list[str]) -> dict[str, dict[int, str]]:
    """The zip's outline files by prefix and number: every member named <prefix><n>.txt."""
    found: dict[str, dict[int, str]] = {}
    for name in names:
        if (m := _NUMBERED.fullmatch(name)) and not name.endswith("/"):
            found.setdefault(m.group(1), {})[int(m.group(2))] = name
    return found


def _offers(z: zipfile.ZipFile, found: dict[str, dict[int, str]], asked: str) -> str:
    """The prefixes the zip holds traced outlines under, the ones most like `asked` first: what an entry's
    `outlines` can be chosen from. A prefix counts when its first file starts with the header."""
    traced = []
    for prefix, files in found.items():
        with z.open(files[min(files)]) as fh:
            if fh.read(16).decode("utf-8-sig", "replace").split()[:2] == ["x", "y"]:
                traced.append(prefix)
    near = difflib.get_close_matches(asked, traced, n=SHOWN, cutoff=0.0)
    return (f"the zip holds traced outlines (files <prefix><n>.txt that start with the header 'x<TAB>y') under "
            f"{len(traced)} prefixes" + (f", those most like it: {near!r}" if len(traced) > SHOWN else f": {near!r}")
            + f"; numbered .txt files under {len(found) - len(traced)} more lack that header and are not read; "
            "`harness list <zip url>` shows every member")


def open_array(src: Source, io: IO) -> Array:
    p = src.params
    pairs, origin, outside = p.get("pairs"), p.get("origin", ORIGINS[0]), p.get("outside", OUTSIDE[0])
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"the urls must name exactly one file, the zip of outline files (not a member of it), got "
                         f"{list(src.urls)!r}; the images go in params.pairs")
    example = "{image: '<zip url>::CellImages/JH15-004_ab_02.tif', outlines: 'CellCoordinates/JH15-004-ab-'}"
    if not isinstance(pairs, list) or not pairs or not all(
            isinstance(e, dict) and set(e) == {"image", "outlines"}
            and all(isinstance(v, str) and v for v in e.values()) for e in pairs):
        raise ValueError(f"params.pairs must list one mapping with the keys 'image' and 'outlines' per z plane, "
                         f"e.g. [{example}], got {pairs!r}")
    if origin not in ORIGINS:
        raise ValueError(f"params.origin must be one of {ORIGINS!r} (the corner y counts from), got {origin!r}")
    if outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {OUTSIDE!r} (what a trace that leaves the image does), "
                         f"got {outside!r}")
    url = src.urls[0]
    images, prefixes = [e["image"] for e in pairs], [e["outlines"] for e in pairs]
    for what, values in (("image", images), ("outlines", prefixes)):
        twice = sorted({v for v in values if values.count(v) > 1})
        if twice:
            raise ValueError(f"params.pairs names the {what} {_some(twice)} more than once; a plane is one image "
                             "with its own outlines")

    with zipfile.ZipFile(io.fetch(url)) as z:
        found = _prefixes(z.namelist())
        texts: list[list[tuple[str, str]]] = []         # per plane: (member, text) in numeric order of <n>
        for prefix in prefixes:
            files = found.get(prefix)
            if not files:
                raise ValueError(f"{url}: no member is named {prefix + '<n>.txt'!r} (params.pairs, outlines: "
                                 f"{prefix!r}); {_offers(z, found, prefix)}")
            if len(files) > MAX_IDS:
                raise ValueError(f"{url}: {len(files)} outlines under {prefix!r} do not fit uint16 ids")
            texts.append([(files[n], z.read(files[n]).decode("utf-8-sig", "replace")) for n in sorted(files)])

    height, width = yx = _grid(io, images[0])
    planes: list[list[Cell]] = []
    for image, found_texts in zip(images, texts):
        cells: list[Cell] = []
        for member, text in found_texts:
            at = f"{url}::{member}"
            xy = _trace(text, at)
            cols = xy[:, 0] - 1
            rows = height - 1 - xy[:, 1] if origin == "bottom-left" else xy[:, 1]
            within = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
            if not within.all() and (outside != "clip" or not within.any()):
                over = max(-int(cols.min()), int(cols.max()) - width + 1,
                           -int(rows.min()), int(rows.max()) - height + 1)
                raise ValueError(
                    f"{at}: x {xy[:, 0].min()}..{xy[:, 0].max()}, y {xy[:, 1].min()}..{xy[:, 1].max()} leaves the "
                    f"image {image} ({width} wide, {height} high: x 1..{width}, y 0..{height - 1}) by up to {over} "
                    f"pixels, {int((~within).sum())} of its {len(within)} points; the outlines of a prefix must be "
                    "pixels of the image they are paired with. params.outside 'clip' draws the part of such a cell "
                    "that is in the image, for traces that pass an edge by a few pixels; a cell with no point in "
                    "the image raises either way")
            cells.append((len(cells) + 1, rows, cols))
        # the larger before the smaller, so that where two cells overlap the smaller keeps the pixels; a tie: in order
        areas = [_area(rows, cols) for _, rows, cols in cells]
        planes.append([cells[i] for i in sorted(range(len(cells)), key=lambda i: -areas[i])])
    return _Labels(io, images, yx, planes)
