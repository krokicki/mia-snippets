"""A label only: the point locations that ONE JSON file holds for a whole set of single-page TIFF images, drawn on
the images' grids, one image per z plane.

The file is one JSON list with one object per image,

    {"img_id": 0, "mask_file": "masks_0000.tif", "locations": [[319, 333], [194, 392], ...],
     "image_file": "img_0000.tif"}

`locations` is a list of pairs, one per point, in pixels of the image `image_file` names. The url of the label is
that file; `params.images` are the urls of the images as the image array's binding lists them, and the planes are
those images in that order, each with the entry whose `image_file` is its file name. The pixel that holds a point
is 1, every other pixel 0 (a points table, not masks). `params.order` says which value of a pair is the row.

`open_array` reads the JSON (the one file there is, and what says which images it covers) and the first image's
header, decoding no pixel; `read` reads the header of each further image whose plane it is asked for, to see that
it has the first one's grid.
"""
import json
import re
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KEYS = {"img_id", "image_file", "mask_file", "locations"}
ORDERS = {"row-column": (0, 1), "column-row": (1, 0)}   # params.order -> where a pair holds (the row, the column)
EXACT = 2 ** 53                                         # whole numbers a float64 still holds exactly


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _name(url: str) -> str:
    """A file's name without its folders (or its zip)."""
    return url.rpartition("::")[2].rpartition("/")[2]


def _grid(io: IO, url: str) -> tuple[int, int]:
    """(rows, columns) of a single-page TIFF from its tags; no pixel is decoded."""
    with _file(io, url) as fh:
        try:
            tif = tifffile.TiffFile(fh)
        except tifffile.TiffFileError as e:
            raise ValueError(f"{url}: not a TIFF ({e}); params.images are the images the points are on") from None
        with tif:
            if len(tif.pages) != 1:
                raise ValueError(f"{url}: the TIFF has {len(tif.pages)} pages; this snippet draws on single-page "
                                 "images, one file per z plane")
            page = tif.pages[0]
            return int(page.imagelength), int(page.imagewidth)


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and -EXACT <= v <= EXACT    # no nan, no inf


def _digits(name: str) -> int | None:
    """The last run of digits before a file name's extension, as a number: 12 for 'img_0012.tif'."""
    runs = re.findall(r"\d+", name.rpartition(".")[0] or name)
    return int(runs[-1]) if runs else None


def _entries(io: IO, url: str) -> dict[str, np.ndarray]:
    """The file's entries by `image_file`, in file order: each one's `locations` as written, (N, 2) float64.
    Anything that is not the layout above raises and says what it found."""
    with _file(io, url) as fh:
        data = fh.read()
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, list):
        has = f"an object with the keys {sorted(doc)[:20]}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{url}: the JSON is {has}; this snippet reads a list with one object per image, each "
                         f"with exactly the keys {sorted(KEYS)}")
    out: dict[str, np.ndarray] = {}
    ids: dict[int, str] = {}
    for n, entry in enumerate(doc):
        if not isinstance(entry, dict) or set(entry) != KEYS:
            has = f"an object with the keys {sorted(entry)[:20]}" if isinstance(entry, dict) else str(entry)[:80]
            raise ValueError(f"{url}: entry {n} of the list is {has}; this snippet reads objects with exactly the "
                             f"keys {sorted(KEYS)}, so nothing a file holds is dropped unseen")
        number, image, mask, pairs = (entry[k] for k in ("img_id", "image_file", "mask_file", "locations"))
        if isinstance(number, bool) or not isinstance(number, int):
            raise ValueError(f"{url}: entry {n}: img_id is {str(number)[:80]!r}, not a whole number")
        for key, value in (("image_file", image), ("mask_file", mask)):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{url}: entry {n}: {key} is {str(value)[:80]!r}, not a file name")
            if _digits(value) != number:
                raise ValueError(f"{url}: entry {n} says which image it is three times, and they differ: img_id "
                                 f"{number}, image_file {image!r}, mask_file {str(mask)[:80]!r}. The number in each "
                                 "file name must be img_id; the points are drawn on image_file, so a file where "
                                 "these part needs a snippet that knows which of them is right")
        if image in out or number in ids:
            other = ids.get(number, image)
            raise ValueError(f"{url}: entry {n} (img_id {number}, image_file {image!r}) is a second entry for an "
                             f"image that has one (img_id or image_file as in the entry of {other!r})")
        if not isinstance(pairs, list):
            raise ValueError(f"{url}: entry {n} ({image}): locations holds a {type(pairs).__name__}, not a list of "
                             "pairs of numbers")
        for k, p in enumerate(pairs):
            if not (isinstance(p, list) and len(p) == 2 and _number(p[0]) and _number(p[1])):
                raise ValueError(f"{url}: entry {n} ({image}): locations[{k}] is {str(p)[:80]}, not a pair of "
                                 "numbers")
        ids[number] = image
        out[image] = np.array(pairs, dtype=np.float64).reshape(-1, 2)
    return out


def _some(names: list[str]) -> str:
    """A list of names for an error: all of a few, the first three and the last of many."""
    return str(names) if len(names) <= 4 else f"{names[:3]} ... {names[-1]!r} ({len(names)} in all)"


def _images(given: list[str], io: IO) -> dict[str, str]:
    """The images of `params.images` by file name, in the given order, each glob as its matches (sorted by name,
    as `io.expand` sorts them). Two images of one file name raise, and so does no image at all."""
    out: dict[str, str] = {}
    for url in (u for g in given for u in io.expand(g)):
        name = _name(url)
        if name in out:
            raise ValueError(f"params.images: {url} is named twice" if out[name] == url else
                             f"params.images: {url} and {out[name]} have one file name, which is what an entry "
                             "names its image by (image_file has no folder); bind each folder's images and the "
                             "file that lists them as an array of their own")
        out[name] = url
    if not out:
        raise ValueError(f"params.images {given} name no file")
    return out


def _pixels(pairs: np.ndarray, order: str) -> tuple[np.ndarray, np.ndarray]:
    """(rows, columns) of the points under `order`, floored: pixel (i, j) covers rows [i, i + 1) and columns
    [j, j + 1)."""
    r, c = ORDERS[order]
    whole = np.floor(pairs).astype(np.int64)
    return whole[:, r], whole[:, c]


def _outside(pairs: np.ndarray, order: str, grid: tuple[int, int]) -> np.ndarray:
    rows, cols = _pixels(pairs, order)
    return (rows < 0) | (rows >= grid[0]) | (cols < 0) | (cols >= grid[1])


def _outside_by_image(entries: dict[str, np.ndarray], order: str, grid: tuple[int, int]) -> dict[str, int]:
    """How many points of each image lie outside the grid under `order`; images with none are left out."""
    counts = {name: int(_outside(pairs, order, grid).sum()) for name, pairs in entries.items()}
    return {name: n for name, n in counts.items() if n}


def _offers(entries: dict[str, np.ndarray], grid: tuple[int, int]) -> str:
    """What the file's pairs and the first image's grid say about each choice of `order`."""
    pairs = np.concatenate(list(entries.values())) if entries else np.zeros((0, 2))
    size = f"the first image is {grid[0]} rows by {grid[1]} columns (rows 0..{grid[0] - 1}, columns 0..{grid[1] - 1})"
    if not len(pairs):
        return f"no points in {len(entries)} entries; {size}"
    span = [f"{pairs[:, k].min():g}..{pairs[:, k].max():g}" for k in (0, 1)]
    each = []
    for order, (r, c) in ORDERS.items():
        out = _outside_by_image(entries, order, grid)
        worst = max(out, key=lambda name: out[name]) if out else None
        each.append(f"{order!r} (rows {span[r]}, columns {span[c]}): {sum(out.values())} point(s) outside in "
                    f"{len(out)} image(s)" + (f", at most {out[worst]} in one ({worst})" if worst else ""))
    return (f"{len(pairs)} pair(s) in {len(entries)} entries, whose first values span {span[0]} and whose second "
            f"values span {span[1]}; {size}. Under each order - {'; '.join(each)}")


class _Planes:
    """One image per z plane, each (Y, X) uint8 with 1 in the pixel of each of its points; axes zyx. `files` is
    one (image url, its pairs as written) per plane."""

    def __init__(self, io: IO, files: list[tuple[str, np.ndarray]], grid: tuple[int, int], order: str):
        self._io, self._files, self._grid, self._order = io, files, grid, order
        self._seen = {0}                # planes whose image's header was read: the first gave `grid`
        self.axes = "zyx"
        self.shape = (len(files),) + grid
        self.dtype = np.dtype("uint8")
        self.access = "plane"           # a region of a plane costs its image's header, read once per image
        self.voxel_size_nm = None       # the JSON states no pixel size

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k, ysel, xsel) for k in range(len(self._files))[z]]
            if planes:
                return np.stack(planes)
            ys, xs = np.arange(self._grid[0])[ysel], np.arange(self._grid[1])[xsel]
            return np.zeros((0,) + ys.shape + xs.shape, self.dtype)
        return self._plane(range(len(self._files))[z], ysel, xsel)      # IndexError when out of range, like numpy

    def _plane(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        """`[ysel, xsel]` of plane k. Only the region asked for is made; a point outside the image marks nothing."""
        image, pairs = self._files[k]
        if k not in self._seen:
            grid = _grid(self._io, image)
            if grid != self._grid:
                raise ValueError(f"{image} is {grid[0]} rows by {grid[1]} columns, not the first image's "
                                 f"{self._grid[0]} by {self._grid[1]}; all images of one array must have one "
                                 "size, so bind the images of another size, and the file that lists them, as "
                                 "another array")
            self._seen.add(k)
        ny, nx = self._grid
        ys, xs = np.arange(ny)[ysel], np.arange(nx)[xsel]       # the rows and columns asked for; IndexError as numpy
        at_y, at_x = np.full(ny, -1, np.int64), np.full(nx, -1, np.int64)   # where each lies in what is returned
        at_y[ys.reshape(-1)] = np.arange(ys.size)
        at_x[xs.reshape(-1)] = np.arange(xs.size)
        rows, cols = _pixels(pairs, self._order)
        inside = ~_outside(pairs, self._order, self._grid)
        i, j = at_y[rows[inside]], at_x[cols[inside]]
        out = np.zeros((ys.size, xs.size), self.dtype)
        out[i[(i >= 0) & (j >= 0)], j[(i >= 0) & (j >= 0)]] = 1
        return out.reshape(ys.shape + xs.shape)


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    images, order, max_outside = params.get("images"), params.get("order"), params.get("max_outside", 0)
    urls = [u for given in src.urls for u in io.expand(given)]
    if len(urls) != 1:
        raise ValueError(f"the urls must name the one JSON file that lists every image's points, got {len(urls)} "
                         f"file(s) {_some(urls)}; bind each such file, with its images, as a label of its own")
    if isinstance(max_outside, bool) or not isinstance(max_outside, int) or max_outside < 0:
        raise ValueError(f"params.max_outside must be a whole number >= 0, got {max_outside!r}")
    entries = _entries(io, urls[0])
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the points are "
                         f"on, as the image array's binding lists them, got {images!r}. {urls[0]} has "
                         f"{len(entries)} entries, for the images (image_file) {_some(list(entries))}")
    tiffs = _images(images, io)
    if entries.keys() != tiffs.keys():
        lone = [name for name in entries if name not in tiffs]
        bare = [tiffs[name] for name in tiffs if name not in entries]
        raise ValueError("params.images and the file's entries do not pair one to one by file name (an entry's "
                         f"image_file is its image's name without folders): {len(lone)} entry(ies) without an "
                         f"image {lone[:3]}, {len(bare)} image(s) without an entry {bare[:3]}. {urls[0]} has "
                         f"{len(entries)} entries, for the images {_some(list(entries))}; params.images name "
                         f"{len(tiffs)} file(s), {_some(list(tiffs))}")
    files = [(tiff, entries[name]) for name, tiff in tiffs.items()]
    grid = _grid(io, files[0][0])
    if not isinstance(order, str) or order not in ORDERS:
        raise ValueError(f"params.order must be one of {list(ORDERS)}, got {order!r}. It says which value of a "
                         "pair is the row (down from the top) and which the column (to the right): 'row-column' "
                         "is [row, column] = [y, x], 'column-row' is [column, row] = [x, y]. "
                         f"{urls[0]} has {_offers(entries, grid)}")
    outside = _outside_by_image(entries, order, grid)
    if outside and max(outside.values()) > max_outside:
        over = {name: n for name, n in outside.items() if n > max_outside}
        name = next(iter(over))
        k = int(np.flatnonzero(_outside(entries[name], order, grid))[0])
        rows, cols = _pixels(entries[name], order)
        raise ValueError(f"{urls[0]}: under order {order!r}, {len(over)} image(s) have more points outside the "
                         f"image than params.max_outside allows ({max_outside} per image; a point outside marks "
                         f"nothing): {_some([f'{name} {n}' for name, n in over.items()])}. The first is "
                         f"locations[{k}] = {entries[name][k].tolist()} of {name}, pixel (row {rows[k]}, column "
                         f"{cols[k]}). The file has {_offers(entries, grid)}")
    return _Planes(io, files, grid, order)
