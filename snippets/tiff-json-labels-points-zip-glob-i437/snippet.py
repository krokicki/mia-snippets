"""A set of single-page grey TIFF images, or the JSON point annotations written for them one file per image and
kept in another folder, from zip members or directory files chosen by glob (or listed one by one), stacked along
z, one file per plane.

An annotation file is one JSON object `{"img_name": <string>, "labels": [[a, b], ...]}`: a list of particle
centres in pixels of its image. It becomes a label plane on the grid of the TIFF with the same file name without
folders and extension (`IMG_ANN/<name>.json` with `IMG/<name>.tiff`), whose size is read from that TIFF's header:
the pixel holding a centre is 1, every other pixel 0. `img_name` is not what pairs them: in the files this was
written for it often names another image (see the README). The label form is the one with `params.images`; its
planes are the images that param names, in that order. `params.order` says which value of a pair is the row,
because the files' README and the files disagree. `"labels": null` is an image that was not annotated, which a
label plane cannot say, so it raises and `params.exclude` leaves such an image out of both arrays.

`open_array` reads the first file's header (labels: the first annotation file and its TIFF's header), decoding
nothing; `read` gets the rest, and of an image only the strips that hold the rows it is asked for.
"""
import json
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KEYS = {"img_name", "labels"}
ORDERS = {"row-column": (0, 1), "column-row": (1, 0)}   # params.order -> where a pair holds (the row, the column)


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _page(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPage:
    """The file's one image, refused unless it is a single page of grey samples (YX)."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes != "YX":
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page grey (YX) images only")
    return tif.pages[0]


def _header(io: IO, url: str) -> tuple[tuple[int, int], np.dtype]:
    """((Y, X), dtype) of a TIFF from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        return (int(page.imagelength), int(page.imagewidth)), np.dtype(page.dtype)


def _rows(io: IO, url: str, want: tuple[tuple[int, int], np.dtype], ysel: int | slice,
          xsel: int | slice) -> np.ndarray:
    """`[ysel, xsel]` of a TIFF's pixels as stored. Of a page stored in strips only the strips that hold the rows
    asked for are read and decoded; a tiled page is decoded whole."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        page = _page(tif, url)
        shape, dtype = (int(page.imagelength), int(page.imagewidth)), np.dtype(page.dtype)
        if (shape, dtype) != want:
            raise ValueError(f"{url}: {dtype} {shape}, not the first file's {want[1]} {want[0]}; all images of one "
                             "array must have one shape and dtype, so bind the files of another as a second array")
        ny, nx = shape
        per = max(1, min(int(page.rowsperstrip), ny))       # rows in a strip; the last strip may hold fewer
        if page.is_tiled or not len(page.dataoffsets) == len(page.databytecounts) == -(-ny // per):
            return np.asarray(page.asarray())[ysel, xsel]
        rows = range(ny)[ysel] if isinstance(ysel, slice) else [range(ny)[ysel]]    # IndexError as numpy's
        if not len(rows):
            return np.zeros((0, nx), dtype)[:, xsel]
        first, last = min(rows) // per, max(rows) // per
        strips = []
        for s in range(first, last + 1):
            tif.filehandle.seek(int(page.dataoffsets[s]))
            data = tif.filehandle.read(int(page.databytecounts[s]))
            strip = page.decode(data, s)[0]
            high = min(per, ny - s * per)
            if strip is None or strip.size != high * nx or strip.dtype != dtype:
                got = "nothing" if strip is None else f"{strip.dtype} {strip.shape}"
                raise ValueError(f"{url}: strip {s} decodes to {got}, not {high} rows of {nx} {dtype} pixels")
            strips.append(strip.reshape(high, nx))
        out = np.concatenate(strips)[np.asarray(rows) - first * per][:, xsel]
        return out if isinstance(ysel, slice) else out[0]


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _points(io: IO, url: str) -> np.ndarray:
    """One annotation file: its `labels` pairs as written, (N, 2) float64, in file order."""
    with _file(io, url) as fh:
        data = fh.read()
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, dict) or set(doc) != KEYS:
        has = f"an object with the keys {sorted(doc)[:20]}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{url}: the JSON is {has}; this snippet reads an object with exactly the keys "
                         f"{sorted(KEYS)}, so nothing a file holds is dropped unseen")
    name, pairs = doc["img_name"], doc["labels"]
    if not isinstance(name, str):
        raise ValueError(f"{url}: img_name is {str(name)[:80]!r}, not a string")
    if pairs is None:
        raise ValueError(f"{url}: labels is null: the image was not annotated, which is not an image without "
                         "points (an empty list) and which a label plane cannot say. Leave the image out of both "
                         f"arrays: add {_stem(url)!r} to params.exclude of this label and of the image array it "
                         "pairs with (and to no other param: params.images stays as that array's urls)")
    if not isinstance(pairs, list):
        raise ValueError(f"{url}: labels holds a {type(pairs).__name__}, not a list of pairs of numbers")
    for n, p in enumerate(pairs):
        if not isinstance(p, list) or len(p) != 2 or not all(_number(v) for v in p):
            raise ValueError(f"{url}: labels[{n}] is {str(p)[:80]}, not a pair of numbers")
    return np.array(pairs, dtype=np.float64).reshape(-1, 2)


def _pixels(pairs: np.ndarray, order: str) -> tuple[np.ndarray, np.ndarray]:
    """(rows, columns) of the points under `order`, floored: pixel (i, j) covers rows [i, i + 1) and columns
    [j, j + 1)."""
    r, c = ORDERS[order]
    whole = np.floor(pairs).astype(np.int64)
    return whole[:, r], whole[:, c]


def _outside(pairs: np.ndarray, order: str, shape: tuple[int, int]) -> np.ndarray:
    rows, cols = _pixels(pairs, order)
    return (rows < 0) | (rows >= shape[0]) | (cols < 0) | (cols >= shape[1])


def _offers(pairs: np.ndarray, shape: tuple[int, int]) -> str:
    """What one annotation file and its image say about each choice of `order`."""
    if not len(pairs):
        return f"no points; its image is {shape[0]} rows by {shape[1]} columns"
    span = [f"{pairs[:, k].min():g}..{pairs[:, k].max():g}" for k in (0, 1)]
    each = "; ".join(f"{order!r} (rows {span[r]}, columns {span[c]}): {int(_outside(pairs, order, shape).sum())} "
                     "point(s) outside" for order, (r, c) in ORDERS.items())
    return (f"{len(pairs)} pair(s) whose first values span {span[0]} and whose second values span {span[1]}; its "
            f"image is {shape[0]} rows by {shape[1]} columns (rows 0..{shape[0] - 1}, columns 0..{shape[1] - 1}). "
            f"Under each order - {each}")


def _paint(shape: tuple[int, int], pairs: np.ndarray, order: str, max_outside: int, url: str) -> np.ndarray:
    """A (Y, X) uint8 plane: 1 in the pixel of each point, 0 elsewhere. A point outside the image marks nothing,
    and more than `max_outside` of them raise. Two points in one pixel mark it once."""
    rows, cols = _pixels(pairs, order)
    out = np.zeros(shape, np.uint8)
    outside = _outside(pairs, order, shape)
    if outside.sum() > max_outside:
        n = int(np.flatnonzero(outside)[0])
        raise ValueError(f"{url}: labels[{n}] = {pairs[n].tolist()} is pixel (row {rows[n]}, column {cols[n]}) "
                         f"under order {order!r}, outside its image; {int(outside.sum())} of the file's points "
                         f"are, and params.max_outside allows {max_outside} per file (points outside mark "
                         f"nothing). The file has {_offers(pairs, shape)}")
    out[rows[~outside], cols[~outside]] = 1
    return out


class _Planes:
    """One file per z plane, each (Y, X); axes zyx. `files` is one (image url, annotation url or None) per plane;
    `order` makes this the label form."""

    def __init__(self, io: IO, files: list[tuple[str, str | None]], order: str | None, max_outside: int):
        self._io, self._files, self._order, self._max_outside = io, files, order, max_outside
        self._last: tuple[int, np.ndarray] | None = None    # the last label plane made
        image, label = files[0]
        self._file_shape, self.dtype = _header(io, image)
        if label is not None:
            pairs = _points(io, label)                      # a file that is not such a JSON fails at open
            self.dtype = np.dtype("uint8")
            if order not in ORDERS:
                raise ValueError(f"params.order must be one of {list(ORDERS)}, got {order!r}. It says which value "
                                 "of a pair is the row (down from the top) and which the column (to the right): "
                                 "'row-column' is [row, column] = [y, x], 'column-row' is [column, row] = [x, y]. "
                                 f"The first annotation file, {label}, has {_offers(pairs, self._file_shape)}")
            _paint(self._file_shape, pairs, order, max_outside, label)  # an order that does not fit fails at open
        self.axes = "zyx"
        self.shape = (len(files),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # the files state no pixel size (see the README)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        ysel, xsel = region.get("y", slice(None)), region.get("x", slice(None))
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._region(k, ysel, xsel) for k in range(len(self._files))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[ysel, xsel].shape,
                                                            self.dtype)
        return self._region(range(len(self._files))[z], ysel, xsel)     # IndexError when out of range, like numpy

    def _region(self, k: int, ysel: int | slice, xsel: int | slice) -> np.ndarray:
        image, label = self._files[k]
        if label is None:
            return _rows(self._io, image, (self._file_shape, self.dtype), ysel, xsel)
        if self._last is None or self._last[0] != k:
            shape = _header(self._io, image)[0]
            if shape != self._file_shape:
                raise ValueError(f"{label}: its image {image} is {shape}, not the first image's "
                                 f"{self._file_shape}; all images of one array must have one shape, so bind the "
                                 "files of another as a second array")
            self._last = (k, _paint(shape, _points(self._io, label), self._order, self._max_outside, label))
        return self._last[1][ysel, xsel]


def _stem(url: str) -> str:
    """A file's name without folders (or the zip) and without its extension."""
    return url.rpartition("/")[2].rpartition("::")[2].rpartition(".")[0]


def _by_stem(urls: list[str], io: IO, what: str) -> dict[str, str]:
    """The files of `urls` by stem, in the given order, each glob as its matches (sorted by name, as `io.expand`
    sorts them). Two files of one stem raise, and so does no file at all."""
    out: dict[str, str] = {}
    for url in (u for given in urls for u in io.expand(given)):
        stem = _stem(url)
        if not stem:
            raise ValueError(f"{url}: a file needs a name and an extension to be paired by")
        if stem in out:
            raise ValueError(f"{what}: {url} and {out[stem]} have one name without folders and extension, which "
                             "is what files are paired by" if out[stem] != url else f"{what}: {url} is named twice")
        out[stem] = url
    if not out:
        raise ValueError(f"{what} name no file")
    return out


def _excluded(exclude: object, stems: set[str]) -> list[str]:
    if exclude is None:
        return []
    if not isinstance(exclude, list) or not exclude or not all(isinstance(s, str) and s for s in exclude):
        raise ValueError("params.exclude must be a list of file names without folders and extension (the images "
                         f"to leave out), got {exclude!r}")
    unknown = [s for s in exclude if s not in stems]
    if unknown:
        raise ValueError(f"params.exclude names {unknown[:5]}, which no file of this array has; its files are "
                         f"named {sorted(stems)[:5]}{' ...' if len(stems) > 5 else ''} ({len(stems)} in all)")
    return exclude


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    images, order, max_outside = params.get("images"), params.get("order"), params.get("max_outside")
    urls = _by_stem(list(src.urls), io, "the urls")
    exclude = _excluded(params.get("exclude"), set(urls))
    if images is None:
        if order is not None or max_outside is not None:
            raise ValueError("params.order and params.max_outside belong to the label form; set params.images "
                             "with them, or drop them for images")
        files: list[tuple[str, str | None]] = [(u, None) for stem, u in urls.items() if stem not in exclude]
    else:
        if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
            raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the "
                             "annotation files were written for, as the image array's binding lists them, got "
                             f"{images!r}")
        if max_outside is None:
            max_outside = 0
        if isinstance(max_outside, bool) or not isinstance(max_outside, int) or max_outside < 0:
            raise ValueError(f"params.max_outside must be a whole number >= 0, got {max_outside!r}")
        tiffs = _by_stem(images, io, "params.images")
        if urls.keys() != tiffs.keys():
            lone = sorted(urls[k] for k in urls.keys() - tiffs.keys())
            bare = sorted(tiffs[k] for k in tiffs.keys() - urls.keys())
            raise ValueError("params.images and the urls do not pair one to one by file name without folders and "
                             f"extension: {len(lone)} annotation file(s) without an image {lone[:3]}, {len(bare)} "
                             f"image(s) without an annotation file {bare[:3]}")
        files = [(tiff, urls[stem]) for stem, tiff in tiffs.items() if stem not in exclude]
    if not files:
        raise ValueError("params.exclude leaves no file of the urls")
    return _Planes(io, files, None if images is None else order if isinstance(order, str) else repr(order),
                   max_outside or 0)
