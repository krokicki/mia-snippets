"""A set of single-page grey TIFF images, or the JSON point lists written for them one file per image, from zip
members or directory files chosen by glob (or listed one by one), stacked along z, one file per plane.

An annotation file is one JSON object `{"img_name": <str>, "labels": [[row, column], ...]}`: a flat list of
object centres in pixels of the image, without classes (Zenodo 21361695, Full_size_image_annotation/IMG_ANN/
<stem>.json). It becomes a label plane on the grid of the TIFF with the same stem, whose size is read from that
TIFF's header: the pixel holding a point is the point's 1-based position in the list, every other pixel is 0.
`img_name` is not read: the files of that deposit hold their own name there, or another image's. The label form is
the one with `params.images`; its planes are those images, in that order, so they pair with the image form bound
with the same urls. `open_array` reads the first file's header (labels: the first annotation file and its TIFF's
header), decoding nothing; `read` gets the rest.
"""
import json
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

KEY = "labels"                      # the key that holds the points
UNREAD = ("img_name",)              # keys the files have beside it, which place nothing
OUTSIDE = ("drop", "clip")          # params.outside
MAX_POINTS = 65535                  # of one file: ids are uint16
LIMIT = 1e9                         # a coordinate is a number between -LIMIT and LIMIT (NaN and inf are not)


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _stem(url: str) -> str:
    """A file's name without folders and extension, which is what pairs an annotation file with its image."""
    return url.rpartition("::")[2].rpartition("/")[2].rpartition(".")[0]


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    """The file's one image, refused unless it is a single grey page."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes != "YX":
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page grey (YX) images only")
    return series[0]


def _header(io: IO, url: str) -> tuple[tuple[int, int], np.dtype]:
    """((Y, X), dtype) of a TIFF from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        return (int(s.shape[0]), int(s.shape[1])), np.dtype(s.dtype)


def _image(io: IO, url: str) -> np.ndarray:
    """A TIFF's pixels as stored, (Y, X)."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        return np.asarray(_series(tif, url).asarray())


def _points(data: bytes, url: str) -> np.ndarray:
    """The (row, column) pairs of one annotation file as an (n, 2) float array, in file order."""
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, dict) or KEY not in doc:
        has = f"an object with the keys {list(doc)[:20]}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{url}: the JSON is {has}, not an object whose key {KEY!r} holds a list of [row, column] "
                         "pixel pairs")
    other = [k for k in doc if k != KEY and k not in UNREAD]
    if other:
        raise ValueError(f"{url}: the JSON has the key(s) {other[:20]} beside {KEY!r} and {list(UNREAD)}; this "
                         f"snippet marks the points of {KEY!r} only and does not drop what it cannot read unseen")
    entries = doc[KEY]
    if entries is None:
        raise ValueError(f"{url}: {KEY!r} is null: the file holds no annotation of its image, which is not an "
                         "empty list (an image looked at, with nothing to mark). Leave the image out of the label "
                         f"and of the image array it pairs with: add {_stem(url)!r} to params.skip on both")
    if not isinstance(entries, list):
        raise ValueError(f"{url}: {KEY!r} holds a {type(entries).__name__}, not a list of [row, column] pairs")
    if len(entries) > MAX_POINTS:
        raise ValueError(f"{url}: {len(entries)} points, more than the {MAX_POINTS} ids of a uint16 plane")
    for n, p in enumerate(entries):
        if (not isinstance(p, list) or len(p) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float))
                                                          or not -LIMIT < v < LIMIT for v in p)):
            raise ValueError(f"{url}: {KEY}[{n}] is {str(p)[:80]}, not a pair of numbers [row, column] in pixels "
                             "of the image")
    return np.array(entries, np.float64).reshape(-1, 2)


def _place(points: np.ndarray, shape: tuple[int, int], outside: str | None, url: str,
           image: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ids, rows, columns) of the pixels the points mark: a point at (row, column) is in pixel (floor(row),
    floor(column)), pixel (i, j) covering rows [i, i + 1) and columns [j, j + 1), and its id is its 1-based
    position in the file's list. A point in no pixel of the image raises, is left out (`drop`) or is moved to the
    nearest pixel (`clip`)."""
    ny, nx = shape
    ids = np.arange(1, len(points) + 1, dtype=np.int64)
    rows, cols = np.floor(points[:, 0]).astype(np.int64), np.floor(points[:, 1]).astype(np.int64)
    out = (rows < 0) | (rows >= ny) | (cols < 0) | (cols >= nx)
    if out.any() and outside is None:
        shown = ", ".join(f"{KEY}[{i - 1}] = [{points[i - 1, 0]:g}, {points[i - 1, 1]:g}]" for i in ids[out][:8])
        raise ValueError(f"{url}: {int(out.sum())} of its {len(points)} points lie outside its image {image} "
                         f"({ny} rows x {nx} columns), read as [row, column]: {shown}"
                         f"{', ...' if out.sum() > 8 else ''}. Set params.outside to 'drop' to leave such points "
                         "out, or to 'clip' to move each to the nearest pixel of the image. If most of a file's "
                         "points are outside, its pairs are in another order or frame, which this snippet does "
                         "not read")
    if outside == "clip":
        return ids, np.clip(rows, 0, ny - 1), np.clip(cols, 0, nx - 1)
    return ids[~out], rows[~out], cols[~out]


def _paint(shape: tuple[int, int], ids: np.ndarray, rows: np.ndarray, cols: np.ndarray, radius: int) -> np.ndarray:
    """A (Y, X) uint16 plane holding each point's id at its pixel. With a radius every pixel whose centre is
    within it of a point's pixel is marked too, a pixel in reach of several points taking the nearest. Two points
    of one pixel, or equally near: the later in the file is kept."""
    ny, nx = shape
    out = np.zeros(shape, np.uint16)
    reach = range(-radius, radius + 1)
    offsets = [(dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius]
    for dy, dx in sorted(offsets, key=lambda o: -(o[0] ** 2 + o[1] ** 2)):  # farthest first, so the nearest stays
        yy, xx = rows + dy, cols + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = ids[ok]
    return out


class _Planes:
    """One file per z plane, axes zyx. `files` is one (image url, annotation url or None) per plane; with
    annotation urls this is the label form."""

    def __init__(self, io: IO, files: list[tuple[str, str | None]], outside: str | None, radius: int):
        self._io, self._files, self._outside, self._radius = io, files, outside, radius
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made
        image, label = files[0]
        self._file_shape, self.dtype = _header(io, image)
        if label is not None:
            self._label(image, label, self._file_shape)     # a file that is not such a JSON fails at open
            self.dtype = np.dtype("uint16")
        self.axes = "zyx"
        self.shape = (len(files),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # a plain TIFF's resolution tags are a print size; the JSON has none

    def _label(self, image: str, label: str, shape: tuple[int, int]) -> np.ndarray:
        with _file(self._io, label) as fh:
            points = _points(fh.read(), label)
        return _paint(shape, *_place(points, shape, self._outside, label, image), self._radius)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in "yx")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._files))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._files))[z])[inner]   # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X), checked against the first file's shape and dtype."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image, label = self._files[k]
        if label is None:
            a = _image(self._io, image)
            if a.shape != self._file_shape or a.dtype != self.dtype:
                raise ValueError(f"{image}: {a.dtype} {a.shape}, not the first file's {self.dtype} "
                                 f"{self._file_shape}; all images of one array must have one shape and dtype, so "
                                 "bind the files of another as a second array")
        else:
            shape = _header(self._io, image)[0]
            if shape != self._file_shape:
                raise ValueError(f"{label}: its image {image} is {shape}, not the first image's "
                                 f"{self._file_shape}; all images of one array must have one shape")
            a = self._label(image, label, shape)
        self._last = (k, a)
        return a


def _by_stem(urls: list[str], io: IO, what: str) -> dict[str, str]:
    """The files the urls name, by stem, in the urls' order: each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) is
    its matching files, sorted by name as `io.expand` sorts them. Two files of one stem raise."""
    out: dict[str, str] = {}
    for url in (u for given in urls for u in io.expand(given)):
        stem = _stem(url)
        if not stem:
            raise ValueError(f"{url}: {what} need a name and an extension to be paired by")
        if stem in out:
            raise ValueError(f"{url} and {out[stem]} have the same stem {stem!r} (the name without folders and "
                             f"extension), which is what {what} are paired and skipped by")
        out[stem] = url
    if not out:
        raise ValueError(f"{what} name no file")
    return out


def _files(src: Source, io: IO, images: list[str] | None, skip: list[str]) -> list[tuple[str, str | None]]:
    """(image, annotation file or None) per plane, without the stems of `skip`: the images in the order their urls
    give, each with the annotation file of its stem. An image without an annotation file, or the reverse, raises;
    so does a skipped stem that no file has."""
    labels = _by_stem(list(src.urls), io, "the urls") if images is not None else None
    tiffs = _by_stem(list(src.urls) if images is None else images, io, "the urls" if images is None
                     else "params.images")
    known = tiffs.keys() | (labels or {}).keys()
    absent = [s for s in skip if s not in known]
    if absent:
        raise ValueError(f"params.skip names {absent}, which no file has as its stem (the name without folders and "
                         f"extension, e.g. {sorted(known)[:5]} of {len(known)})")
    if labels is not None:
        labels = {s: u for s, u in labels.items() if s not in skip}
    tiffs = {s: u for s, u in tiffs.items() if s not in skip}
    if labels is not None and labels.keys() != tiffs.keys():
        lone = sorted(labels[k] for k in labels.keys() - tiffs.keys())
        bare = sorted(tiffs[k] for k in tiffs.keys() - labels.keys())
        raise ValueError(f"params.images and the urls do not pair one to one by stem: {len(lone)} annotation "
                         f"file(s) without an image {lone[:3]}, {len(bare)} image(s) without an annotation file "
                         f"{bare[:3]}")
    if not tiffs:
        raise ValueError("params.skip leaves no file")
    return [(tiff, labels[stem] if labels is not None else None) for stem, tiff in tiffs.items()]


def open_array(src: Source, io: IO) -> Array:
    images, skip = src.params.get("images"), src.params.get("skip")
    outside, radius = src.params.get("outside"), src.params.get("radius")
    if skip is None:
        skip = []
    if not isinstance(skip, list) or not all(isinstance(s, str) and s for s in skip) or len(set(skip)) != len(skip):
        raise ValueError("params.skip must be a list of file stems (names without folders and extension), each "
                         f"once, got {skip!r}")
    if images is None:
        if outside is not None or radius is not None:
            raise ValueError("params.outside and params.radius belong to the label form; set params.images with "
                             "them (the urls of the TIFFs the JSON files annotate), or drop them for images")
        return _Planes(io, _files(src, io, None, skip), None, 0)
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the annotation "
                         f"files were written for, as the image array's binding lists them, got {images!r}")
    if outside is not None and outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {list(OUTSIDE)} or absent (a point outside its image "
                         f"then raises), got {outside!r}")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    return _Planes(io, _files(src, io, images, skip), outside, radius)
