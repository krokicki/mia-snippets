"""A set of single-page TIFF images, or the JSON cell centre annotations written beside them one file per image,
from zip members or directory files chosen by glob (or listed one by one), stacked along z, one file per plane.

An image keeps its samples: a grey TIFF is `zyx`, an RGB one three `c` planes (`zcyx`). An annotation file is one
JSON object `{"scaling": <number>, "cell_cores": [[x, y], ...]}` (NeuroCellCentreDB): a list of cell centres, x
to the right and y down from the top-left corner. It becomes a label plane on the grid of its image, whose size is
read from that image's TIFF header: the pixel holding a centre is 1, every other pixel 0. The label form is the
one with `params.images`; its planes are the images that param names, in that order, each with the annotation
file of the same url without its extension (folders included, so `train/a/Chip03-000` and `test/b/Chip03-000`
are two images). `params.coordinates` says how a pair maps to a pixel, because the files do not say what
`scaling` is for. `open_array` reads the first file's header (labels: the first annotation file and its TIFF's
header), decoding nothing; `read` gets the rest.
"""
import json
import math
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

EPS = 1e-6      # pixels: a product such as 0.29 * 100 = 28.999999999999996 is the whole number it stands for
KEYS = {"scaling", "cell_cores"}
COORDINATES = {     # params.coordinates -> what a written coordinate is multiplied by to give pixels
    "pixels": lambda scaling: 1.0,                  # [x, y] are pixels of the TIFF; `scaling` is not applied
    "times-scaling": lambda scaling: scaling,       # [x, y] are pixels of an image `scaling` times smaller
    "over-scaling": lambda scaling: 1.0 / scaling,  # [x, y] are pixels of an image `scaling` times larger
}

Cores = tuple[float, list[tuple[float, float]]]     # `scaling`, and the [x, y] pairs as written


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _series(tif: tifffile.TiffFile, url: str) -> tifffile.TiffPageSeries:
    """The file's one image, refused unless it is a single page of grey (YX) or colour (YXS, SYX) samples."""
    series = tif.series
    if len(series) != 1 or len(tif.pages) != 1 or series[0].axes not in ("YX", "YXS", "SYX"):
        first = f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read"
        raise ValueError(f"{url}: the TIFF has {len(tif.pages)} page(s) in {len(series)} series, {first}; this "
                         "snippet reads single-page YX or YXS (RGB) images only")
    return series[0]


def _header(io: IO, url: str) -> tuple[tuple[int, ...], np.dtype]:
    """((Y, X) or (C, Y, X), dtype) of a TIFF as `_image` returns it, from its tags; no pixel is decoded."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        shape = tuple(int(n) for n in s.shape)
        return (shape[2:] + shape[:2] if s.axes == "YXS" else shape), np.dtype(s.dtype)


def _image(io: IO, url: str) -> np.ndarray:
    """A TIFF's pixels as stored, (Y, X) or with the samples first (C, Y, X)."""
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        s = _series(tif, url)
        a = np.asarray(s.asarray())
        return np.ascontiguousarray(np.moveaxis(a, 2, 0)) if s.axes == "YXS" else a


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _cores(io: IO, url: str) -> Cores:
    """One annotation file: its `scaling` and its `cell_cores` pairs as written, in file order."""
    with _file(io, url) as fh:
        data = fh.read()
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, dict) or set(doc) != KEYS:
        has = f"an object with the keys {sorted(doc)}" if isinstance(doc, dict) else f"a {type(doc).__name__}"
        raise ValueError(f"{url}: the JSON is {has}; this snippet reads an object with exactly the keys "
                         f"{sorted(KEYS)}, so nothing a file holds is dropped unseen")
    scaling, pairs = doc["scaling"], doc["cell_cores"]
    if not _number(scaling) or scaling <= 0:
        raise ValueError(f"{url}: scaling is {str(scaling)[:80]!r}, not a number above 0")
    if not isinstance(pairs, list):
        raise ValueError(f"{url}: cell_cores holds a {type(pairs).__name__}, not a list of [x, y] pairs")
    for n, p in enumerate(pairs):
        if not isinstance(p, list) or len(p) != 2 or not all(_number(v) for v in p):
            raise ValueError(f"{url}: cell_cores[{n}] is {str(p)[:80]}, not a pair of numbers [x, y]")
    return float(scaling), [(float(x), float(y)) for x, y in pairs]


def _pixels(cores: Cores, how: str) -> tuple[np.ndarray, np.ndarray]:
    """(columns, rows) of the cell centres under `how`: a coordinate times its factor, floored. Pixel (i, j)
    covers x in [j, j + 1) and y in [i, i + 1); a product within EPS below a whole number is that number."""
    scaling, pairs = cores
    xy = np.array(pairs, dtype=np.float64).reshape(-1, 2) * COORDINATES[how](scaling)
    cols, rows = (np.floor(xy[:, k] + EPS).astype(np.int64) for k in (0, 1))
    return cols, rows


def _extent(cores: Cores, how: str) -> str:
    cols, rows = _pixels(cores, how)
    if not len(cols):
        return "no points"
    return f"columns {cols.min()}..{cols.max()}, rows {rows.min()}..{rows.max()}"


def _fits(cores: Cores, how: str, shape: tuple[int, int]) -> bool:
    cols, rows = _pixels(cores, how)
    return bool(np.all((cols >= 0) & (cols < shape[1]) & (rows >= 0) & (rows < shape[0])))


def _offers(cores: Cores, shape: tuple[int, int]) -> str:
    """What one annotation file and its image say about each choice of `coordinates`."""
    scaling, pairs = cores
    each = "; ".join(f"{how!r}: {_extent(cores, how)}, {'all' if _fits(cores, how, shape) else 'NOT all'} inside"
                     for how in COORDINATES)
    return (f"scaling {scaling:g} and {len(pairs)} [x, y] pair(s), its image is {shape[1]} wide and {shape[0]} "
            f"high (columns 0..{shape[1] - 1}, rows 0..{shape[0] - 1}). The pairs as pixels under each choice - "
            f"{each}")


def _paint(shape: tuple[int, int], cores: Cores, how: str, radius: int, url: str) -> np.ndarray:
    """A (Y, X) uint8 plane: 1 in the pixel of each cell centre, 0 elsewhere. A centre outside the image raises.
    With a radius every pixel whose centre is within it of a cell centre's pixel is 1 too. Two centres in one
    pixel mark it once."""
    ny, nx = shape
    cols, rows = _pixels(cores, how)
    out = np.zeros(shape, np.uint8)
    outside = np.flatnonzero((cols < 0) | (cols >= nx) | (rows < 0) | (rows >= ny))
    if len(outside):
        n = int(outside[0])
        raise ValueError(f"{url}: cell_cores[{n}] = {[float(v) for v in cores[1][n]]} is pixel (column {cols[n]}, "
                         f"row {rows[n]}) under coordinates {how!r}, outside its image; {len(outside)} of the "
                         f"file's points are. The file has {_offers(cores, shape)}")
    reach = range(-radius, radius + 1)
    for dy, dx in ((dy, dx) for dy in reach for dx in reach if dy * dy + dx * dx <= radius * radius):
        yy, xx = rows + dy, cols + dx
        ok = (yy >= 0) & (yy < ny) & (xx >= 0) & (xx < nx)
        out[yy[ok], xx[ok]] = 1
    return out


class _Planes:
    """One file per z plane. Images: (Y, X) or (C, Y, X) per file, axes z[c]yx. Labels: (Y, X), axes zyx.
    `files` is one (image url, annotation url or None) per plane; `how` makes this the label form."""

    def __init__(self, io: IO, files: list[tuple[str, str | None]], how: str | None, radius: int):
        self._io, self._files, self._how, self._radius = io, files, how, radius
        self._last: tuple[int, np.ndarray] | None = None    # the last plane made: its c planes are read in turn
        image, label = files[0]
        self._file_shape, self.dtype = _header(io, image)
        if label is not None:
            cores = _cores(io, label)                       # a file that is not such a JSON fails at open
            self._file_shape = self._file_shape[-2:]
            self.dtype = np.dtype("uint8")
            if how not in COORDINATES:
                raise ValueError(f"params.coordinates must be one of {list(COORDINATES)}, got {how!r}. It says how "
                                 "an [x, y] pair of cell_cores maps to a pixel (column, row), which the files do "
                                 "not state: 'pixels' takes the pair as written, 'times-scaling' multiplies it by "
                                 "the file's scaling, 'over-scaling' divides it by that. The first annotation "
                                 f"file, {label}, has {_offers(cores, self._file_shape)}")
            _paint(self._file_shape, cores, how, 0, label)  # a choice that puts its points outside fails at open
        self.axes = "z" + ("c" if len(self._file_shape) == 3 else "") + "yx"
        self.shape = (len(files),) + self._file_shape
        self.access = "plane"           # a y/x region costs its file: one member, staged whole when deflated
        self.voxel_size_nm = None       # the files state no pixel size (see the README)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        inner = tuple(region.get(a, slice(None)) for a in self.axes if a != "z")
        z = region.get("z", slice(None))
        if isinstance(z, slice):
            planes = [self._plane(k)[inner] for k in range(len(self._files))[z]]
            return np.stack(planes) if planes else np.zeros((0,) + np.zeros(self._file_shape, bool)[inner].shape,
                                                            self.dtype)
        return self._plane(range(len(self._files))[z])[inner]   # IndexError when out of range, like numpy

    def _plane(self, k: int) -> np.ndarray:
        """File k as (Y, X) or (C, Y, X), checked against the first file's shape and dtype."""
        if self._last is not None and self._last[0] == k:
            return self._last[1]
        image, label = self._files[k]
        if label is None:
            a = _image(self._io, image)
            if a.shape != self._file_shape or a.dtype != self.dtype:
                raise ValueError(f"{image}: {a.dtype} {a.shape}, not the first file's {self.dtype} "
                                 f"{self._file_shape}; all images of one array must have one shape and dtype, so "
                                 "bind the files of another as a second array (a glob per folder or size)")
        else:
            shape = _header(self._io, image)[0][-2:]
            if shape != self._file_shape:
                raise ValueError(f"{label}: its image {image} is {shape}, not the first image's "
                                 f"{self._file_shape}; all images of one array must have one shape, so bind the "
                                 "files of another as a second array (a glob per folder or size)")
            a = _paint(shape, _cores(self._io, label), self._how, self._radius, label)
        self._last = (k, a)
        return a


def _expand(urls: list[str], io: IO, what: str) -> list[str]:
    """Each glob url (`<zip>::<glob>`, `<dir>/::<glob>`) as its matching files, sorted by name as `io.expand`
    sorts them; other urls pass through. The order of the urls is kept."""
    out = [u for url in urls for u in io.expand(url)]
    if not out:
        raise ValueError(f"{what} name no file")
    if len(set(out)) != len(out):
        raise ValueError(f"{what} (after glob expansion) name the same file twice")
    return out


def _by_path(urls: list[str], what: str) -> dict[str, str]:
    """Files by their url without the extension, folders (and the zip) included, in the given order."""
    out: dict[str, str] = {}
    for url in urls:
        name = url.rpartition("/")[2].rpartition("::")[2]
        stem, dot, _ = name.rpartition(".")
        if not stem:
            raise ValueError(f"{url}: {what} needs a name and an extension to be paired by")
        key = url[:len(url) - len(name)] + stem
        if key in out:
            raise ValueError(f"{url} and {out[key]} differ only in their extension; {what}s are paired by their "
                             "url without it")
        out[key] = url
    return out


def _pairs(urls: list[str], images: list[str], io: IO) -> list[tuple[str, str | None]]:
    """(image, annotation file) per plane: the images in the order `images` gives them, each with the annotation
    file of the same url without the extension. An image without an annotation file, or the reverse, raises."""
    labels = _by_path(_expand(urls, io, "the urls"), "an annotation file")
    tiffs = _by_path(_expand(images, io, "params.images"), "an image")
    if labels.keys() != tiffs.keys():
        lone = sorted(labels[k] for k in labels.keys() - tiffs.keys())
        bare = sorted(tiffs[k] for k in tiffs.keys() - labels.keys())
        raise ValueError("params.images and the urls do not pair one to one by url without the extension (an "
                         f"annotation file lies beside its image, under its name): {len(lone)} annotation file(s) "
                         f"without an image {lone[:3]}, {len(bare)} image(s) without an annotation file "
                         f"{bare[:3]}")
    return [(tiff, labels[key]) for key, tiff in tiffs.items()]


def open_array(src: Source, io: IO) -> Array:
    images, how, radius = src.params.get("images"), src.params.get("coordinates"), src.params.get("radius")
    if images is None:
        if how is not None or radius is not None:
            raise ValueError("params.coordinates and params.radius belong to the label form; set params.images "
                             "with them, or drop them for images")
        return _Planes(io, [(u, None) for u in _expand(list(src.urls), io, "the urls")], None, 0)
    if not isinstance(images, list) or not images or not all(isinstance(u, str) and u for u in images):
        raise ValueError("params.images must be the list of the urls (globs included) of the TIFFs the annotation "
                         f"files were written for, as the image array's binding lists them, got {images!r}")
    if radius is None:
        radius = 0
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    return _Planes(io, _pairs(list(src.urls), images, io), how if isinstance(how, str) else repr(how), radius)
