"""Fields of view kept one folder each: in a folder, one TIFF per channel whose single page holds the z planes as
its samples per pixel (axes YXS, written so by MATLAB), and one JSON file of 3D points.

Image form (no `params.images`): the urls name the channel TIFFs of one or more folders (zip members, plain urls
or globs). The files named in `params.channels` are the c axis, a folder's z planes are its files' samples, and
the folders follow each other along z: `czyx (C, N * nz, ny, nx)`. A read costs the strips that hold its rows, in
the files of its channels and folders.

Label form (`params.images`): the urls name the JSON files, one per folder, each an object whose keys hold lists
of `[a, b, plane]` points. `params.images` are the image array's urls; a JSON file belongs to the images of its
own folder, whatever the files are called. The voxel that holds a point of key number k of `params.keys` is k,
every other voxel 0, on the grid of the folder's TIFFs: `zyx (N * nz, ny, nx)`. `params.order` says which of the
first two values is the column and `params.first_index` what number the files give the first pixel and plane.

`open_array` reads the listings and the first file's header (labels: also the first JSON file); `read` the rest.
"""
import json
import math
from collections import Counter, OrderedDict
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

ORDERS = {"column-row": (1, 0), "row-column": (0, 1)}   # params.order -> where a point holds (its row, its column)
STRIP_CACHE = 320 << 20      # bytes of decoded strips kept (two whole files of the dataset this was written for)
OPEN_FILES = 6               # TIFFs kept open, most recently used
GAP = 1 << 16                # bytes between two strips of a file that are still read as one run
JSON_FILES = 256             # parsed JSON files kept
Sel = int | slice


def _file(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:          # a deflated member, or a server without Range: stage the whole file
        return io.fetch(url).open("rb")


def _folder(url: str) -> str:
    """The folder of a file url; a zip member's is `<zip url>::<its folder in the zip>`."""
    if "::" in url:
        container, member = url.split("::", 1)
        return f"{container}::{member.rpartition('/')[0]}"
    return url.rpartition("/")[0]


def _name(url: str) -> str:
    return url.split("::", 1)[-1].rpartition("/")[2]


def _short(urls: list[str], n: int = 3) -> str:
    return ", ".join(repr(u) for u in urls[:n]) + (f" and {len(urls) - n} more" if len(urls) > n else "")


def _expand(io: IO, urls: list[str], what: str) -> list[str]:
    """The files the urls stand for, in binding order, each glob as its matches sorted by name."""
    if not urls:
        raise ValueError(f"{what}: no urls")
    files: list[str] = []
    for url in urls:
        if not isinstance(url, str):
            raise ValueError(f"{what}: {url!r} is not a url")
        files += io.expand(url)
    twice = [u for u, n in Counter(files).items() if n > 1]
    if twice:
        raise ValueError(f"{what} name {len(twice)} file(s) more than once: {_short(twice)}")
    return files


def _by_folder(files: list[str]) -> "OrderedDict[str, dict[str, str]]":
    """folder -> {file name: url}, the folders in the order their first file comes in."""
    folders: OrderedDict[str, dict[str, str]] = OrderedDict()
    for url in files:
        folders.setdefault(_folder(url), {})[_name(url)] = url
    return folders


def _names(folders: "OrderedDict[str, dict[str, str]]") -> str:
    count = Counter(name for files in folders.values() for name in files)
    return ", ".join(f"{name!r} (in {n})" for name, n in sorted(count.items())[:20])


def _index(sel: Sel, size: int, axis: str) -> tuple[list[int], bool]:
    """A region's selection on one axis as its indices, and whether the axis stays in the result."""
    if isinstance(sel, slice):
        return list(range(size)[sel]), True
    i = int(sel)
    if not -size <= i < size:
        raise IndexError(f"{axis} index {i} is out of range for size {size}")
    return [i % size], False


# ---------------------------------------------------------------------------------------------------- images

class _Layout:
    """What one TIFF's tags say: a single page of YXS samples in strips."""

    def __init__(self, tif: tifffile.TiffFile, url: str):
        series, pages = tif.series, tif.pages
        page = pages[0] if len(pages) else None
        ok = (page is not None and len(pages) == 1 and len(series) == 1 and series[0].axes == "YXS"
              and int(page.planarconfig) == 1 and not page.is_tiled)
        if ok:
            self.shape = (int(page.imagelength), int(page.imagewidth), int(page.samplesperpixel))   # ny, nx, nz
            self.dtype = np.dtype(page.dtype)
            self.per = max(1, min(int(page.rowsperstrip), self.shape[0]))     # rows in a strip but the last
            ok = len(page.dataoffsets) == len(page.databytecounts) == -(-self.shape[0] // self.per)
        if not ok:
            first = (f"the first with axes {series[0].axes!r} {tuple(series[0].shape)}" if series else "none to read")
            how = "" if page is None else (f", planar configuration {int(page.planarconfig)}, "
                                           f"{'tiles' if page.is_tiled else 'strips'}")
            raise ValueError(f"{url}: the TIFF has {len(pages)} page(s) in {len(series)} series, {first}{how}; this "
                             "snippet reads a single page whose samples per pixel are the z planes (axes YXS, the "
                             "samples of a pixel stored together, in strips)")

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Layout) and (self.shape, self.dtype) == (other.shape, other.dtype)

    def __str__(self) -> str:
        ny, nx, nz = self.shape
        return f"{self.dtype} {ny} rows x {nx} columns x {nz} samples"


def _layout(io: IO, url: str) -> _Layout:
    with _file(io, url) as fh, tifffile.TiffFile(fh) as tif:
        return _Layout(tif, url)


class _Images:
    """czyx: c the files named by params.channels, z the samples of each folder's files, folder after folder."""

    axes = "czyx"
    access = "chunk"            # a box costs the strips of its rows, never a whole plane's
    voxel_size_nm = None        # MATLAB's plain TIFFs state no calibration

    def __init__(self, io: IO, stacks: list[list[str]], first: _Layout):
        self._io, self._stacks, self._first = io, stacks, first     # stacks[folder][channel] = url
        ny, nx, nz = first.shape
        self.shape = (len(stacks[0]), len(stacks) * nz, ny, nx)
        self.dtype = first.dtype
        self._open: OrderedDict[str, tuple[tifffile.TiffFile, _Layout]] = OrderedDict()
        self._strips: OrderedDict[tuple[str, int], np.ndarray] = OrderedDict()

    def _tiff(self, url: str) -> tuple[tifffile.TiffFile, _Layout]:
        if url in self._open:
            self._open.move_to_end(url)
            return self._open[url]
        tif = tifffile.TiffFile(_file(self._io, url))
        try:
            layout = _Layout(tif, url)
            if layout != self._first:
                raise ValueError(f"{url}: {layout}, not the first file's {self._first}; all files of one array must "
                                 "have one shape and dtype, so bind the folders of another as a second array")
        except Exception:
            tif.close()
            raise
        self._open[url] = tif, layout
        while len(self._open) > OPEN_FILES:
            self._open.popitem(last=False)[1][0].close()
        return tif, layout

    def _load(self, url: str, wanted: list[int]) -> dict[int, np.ndarray]:
        """The strips `wanted` of a file, decoded: each (its rows, nx, nz). Those not kept from an earlier read are
        read from the file run by run: strips that follow each other in the file are one read, so one request."""
        got = {s: self._strips[url, s] for s in wanted if (url, s) in self._strips}
        missing = [s for s in wanted if s not in got]
        if missing:
            tif, layout = self._tiff(url)
            ny, nx, nz = layout.shape
            page = tif.pages[0]
            at = [int(page.dataoffsets[s]) for s in missing]
            size = [int(page.databytecounts[s]) for s in missing]
            k = 0
            while k < len(missing):
                end = k + 1         # a run: each strip starts where the one before ends, or within GAP after it
                while end < len(missing) and 0 <= at[end] - (at[end - 1] + size[end - 1]) <= GAP:
                    end += 1
                tif.filehandle.seek(at[k])
                data = tif.filehandle.read(at[end - 1] + size[end - 1] - at[k])
                for m in range(k, end):
                    s = missing[m]
                    strip = page.decode(data[at[m] - at[k]:at[m] - at[k] + size[m]], s)[0]
                    high = min(layout.per, ny - s * layout.per)
                    if strip is None or strip.size != high * nx * nz or strip.dtype != layout.dtype:
                        has = "nothing" if strip is None else f"{strip.dtype} {strip.shape}"
                        raise ValueError(f"{url}: strip {s} decodes to {has}, not {high} rows of {nx} x {nz} "
                                         f"{layout.dtype} samples")
                    got[s] = strip.reshape(high, nx, nz)
                k = end
        for s in wanted:            # the most recently used last
            self._strips[url, s] = got[s]
            self._strips.move_to_end((url, s))
        held = sum(a.nbytes for a in self._strips.values())
        while held > STRIP_CACHE and len(self._strips) > 1:
            held -= self._strips.popitem(last=False)[1].nbytes
        return got

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        (cs, zs, ys, xs), keep = zip(*(_index(region.get(a, slice(None)), n, a) for a, n in zip(self.axes, self.shape)))
        ny, nx, nz = self._first.shape
        out = np.zeros((len(cs), len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            per = self._first.per
            cols, yarr = np.asarray(xs), np.asarray(ys)
            contiguous = len(xs) == xs[-1] - xs[0] + 1
            xsel: slice | np.ndarray = slice(xs[0], xs[-1] + 1) if contiguous else cols
            folders: dict[int, list[int]] = {}
            for at, z in enumerate(zs):
                folders.setdefault(z // nz, []).append(at)
            for folder, where in folders.items():
                planes = np.asarray([zs[at] % nz for at in where])
                for ci, c in enumerate(cs):
                    url = self._stacks[folder][c]
                    strips = self._load(url, sorted({y // per for y in ys}))
                    for s, strip in strips.items():
                        mine = np.flatnonzero(yarr // per == s)
                        block = strip[yarr[mine] - s * per][:, xsel][:, :, planes]      # rows, columns, planes
                        out[ci, np.asarray(where)[:, None], mine[None, :]] = np.moveaxis(block, 2, 0)
        return out[tuple(slice(None) if k else 0 for k in keep)]


def _open_images(src: Source, io: IO) -> Array:
    params = src.params
    extra = sorted(set(params) - {"channels"})
    if extra:
        raise ValueError(f"params {extra} belong to the label form, which is the one with params.images (the urls "
                         "of the image array a JSON file's points are marked on); an image array takes channels only")
    folders = _by_folder(_expand(io, list(src.urls), "the urls"))
    channels = params.get("channels")
    offer = (f"The urls name {sum(len(f) for f in folders.values())} file(s) in {len(folders)} folder(s), with the "
             f"file names {_names(folders)}")
    if (not isinstance(channels, list) or not channels or not all(isinstance(c, str) for c in channels)
            or len(set(channels)) != len(channels)):
        raise ValueError(f"params.channels must list, in the order of the c axis, the name of each channel's file in "
                         f"a folder (no name twice), e.g. ['data_gH2AX.tif', 'data_53BP1.tif']; got {channels!r}. "
                         f"{offer}")
    lacking = [f for f, files in folders.items() if not all(c in files for c in channels)]
    if lacking:
        first = lacking[0]
        raise ValueError(f"{len(lacking)} of the {len(folders)} folder(s) the urls name lack a file of "
                         f"params.channels {channels}: {_short(lacking)}; the first holds {sorted(folders[first])} "
                         f"of the urls' files. {offer}")
    stacks = [[files[c] for c in channels] for files in folders.values()]
    return _Images(io, stacks, _layout(io, stacks[0][0]))


# ---------------------------------------------------------------------------------------------------- labels

def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _document(io: IO, url: str) -> dict[str, np.ndarray]:
    """One JSON file: every key that holds a list of triples of numbers, as (n, 3) float64 in file order."""
    with _file(io, url) as fh:
        data = fh.read()
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except ValueError as e:     # UnicodeDecodeError and JSONDecodeError are ValueErrors
        raise ValueError(f"{url}: not a JSON document: {e}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{url}: the JSON is a {type(doc).__name__}, not an object of keys that hold point lists")
    out = {}
    for key, value in doc.items():
        if isinstance(value, list) and value and _number(value[0]) and len(value) == 3:
            value = [value]     # MATLAB's jsonencode writes a list of one point as the point itself
        if not isinstance(value, list):
            raise ValueError(f"{url}: key {key!r} holds a {type(value).__name__}, not a list of [a, b, plane] points")
        for n, p in enumerate(value):
            if not isinstance(p, list) or len(p) != 3 or not all(_number(v) for v in p):
                raise ValueError(f"{url}: {key!r}[{n}] is {str(p)[:80]}, not three numbers [a, b, plane]")
        out[key] = np.array(value, dtype=np.float64).reshape(-1, 3)
    return out


def _voxels(points: np.ndarray, order: str, first_index: int) -> np.ndarray:
    """(n, 3) int64 (plane, row, column) of the points, 0-based and floored."""
    r, c = ORDERS[order]
    return np.floor(points[:, [2, r, c]] - first_index).astype(np.int64)


def _outside(points: np.ndarray, order: str, first_index: int, grid: tuple[int, int, int]) -> np.ndarray:
    v = _voxels(points, order, first_index)
    return ((v < 0) | (v >= np.asarray(grid))).any(axis=1)


def _offers(doc: dict[str, np.ndarray], grid: tuple[int, int, int]) -> str:
    """What one JSON file and its folder's grid say about each choice of keys, order and first_index."""
    nz, ny, nx = grid
    said = [f"The grid of its folder's images is {nz} planes x {ny} rows x {nx} columns"]
    for key, pts in doc.items():
        if not len(pts):
            said.append(f"key {key!r}: no points")
            continue
        span = [f"{pts[:, k].min():g}..{pts[:, k].max():g}" for k in range(3)]
        each = ", ".join(f"{order}/{base}: {int(_outside(pts, order, base, grid).sum())}"
                         for order in ORDERS for base in (0, 1, 2))
        said.append(f"key {key!r}: {len(pts)} point(s), first values {span[0]}, second values {span[1]}, third "
                    f"values (the plane) {span[2]}; points outside the grid under each order/first_index: {each}")
    return "; ".join(said)


class _Points:
    """zyx: the voxel holding a point of key number k (from 1) of params.keys is k, every other voxel 0."""

    axes = "zyx"
    access = "plane"            # a plane costs its folder's JSON file, whatever the box
    voxel_size_nm = None

    def __init__(self, io: IO, files: list[str], grid: tuple[int, int, int], keys: list[str], order: str,
                 first_index: int, max_outside: int):
        self._io, self._files, self._grid = io, files, grid
        self._keys, self._order, self._first_index, self._max_outside = keys, order, first_index, max_outside
        nz, ny, nx = grid
        self.shape = (len(files) * nz, ny, nx)
        self.dtype = np.dtype(np.uint8 if len(keys) < 256 else np.uint16)
        self._docs: OrderedDict[int, tuple[np.ndarray, np.ndarray]] = OrderedDict()

    def _marks(self, folder: int) -> tuple[np.ndarray, np.ndarray]:
        """((n, 3) voxels inside the grid, their ids) of one folder's file, the listed keys in order."""
        if folder in self._docs:
            self._docs.move_to_end(folder)
            return self._docs[folder]
        url = self._files[folder]
        doc = _document(self._io, url)
        if not any(k in doc for k in self._keys):
            raise ValueError(f"{url}: the file has none of params.keys {self._keys}; it has the keys {sorted(doc)}. "
                             "A file may lack some of the listed keys (they mark nothing there), not all of them")
        voxels, ids, outside = [], [], 0
        for number, key in enumerate(self._keys, start=1):
            pts = doc.get(key)
            if pts is None or not len(pts):
                continue
            out = _outside(pts, self._order, self._first_index, self._grid)
            outside += int(out.sum())
            if outside > self._max_outside:
                bad = pts[out][0]
                raise ValueError(
                    f"{url}: point {bad.tolist()} of key {key!r} is outside the grid under order {self._order!r} "
                    f"and first_index {self._first_index}; {outside} point(s) of the file's listed keys so far are, "
                    f"and params.max_outside allows {self._max_outside}. {_offers(doc, self._grid)}")
            v = _voxels(pts[~out], self._order, self._first_index)
            voxels.append(v)
            ids.append(np.full(len(v), number, self.dtype))
        marks = ((np.concatenate(voxels), np.concatenate(ids)) if voxels
                 else (np.zeros((0, 3), np.int64), np.zeros(0, self.dtype)))
        self._docs[folder] = marks
        while len(self._docs) > JSON_FILES:
            self._docs.popitem(last=False)
        return marks

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        (zs, ys, xs), keep = zip(*(_index(region.get(a, slice(None)), n, a) for a, n in zip(self.axes, self.shape)))
        nz, ny, nx = self._grid
        out = np.zeros((len(zs), len(ys), len(xs)), self.dtype)
        if out.size:
            row_at = np.full(ny, -1, np.int64)
            row_at[np.asarray(ys)] = np.arange(len(ys))
            col_at = np.full(nx, -1, np.int64)
            col_at[np.asarray(xs)] = np.arange(len(xs))
            for at, z in enumerate(zs):
                voxels, ids = self._marks(z // nz)
                here = voxels[:, 0] == z % nz
                i, j = row_at[voxels[here, 1]], col_at[voxels[here, 2]]
                inside = (i >= 0) & (j >= 0)
                out[at, i[inside], j[inside]] = ids[here][inside]      # in key order: a later key's point stays
        return out[tuple(slice(None) if k else 0 for k in keep)]


def _open_points(src: Source, io: IO) -> Array:
    params = src.params
    if "channels" in params:
        raise ValueError("params.channels belongs to the image form; a label (params.images) marks points on the "
                         "grid of its folder's images, which have one grid whatever the channel")
    images = params["images"]
    if not isinstance(images, list) or not images:
        raise ValueError(f"params.images must be the list of urls of the image array the points are marked on, as "
                         f"that array's binding lists them; got {images!r}")
    image_folders = _by_folder(_expand(io, images, "params.images"))
    json_folders = _by_folder(_expand(io, list(src.urls), "the urls"))
    crowded = [f for f, files in json_folders.items() if len(files) > 1]
    if crowded:
        raise ValueError(f"the urls name more than one file in {len(crowded)} folder(s), e.g. {crowded[0]!r}: "
                         f"{sorted(json_folders[crowded[0]])}; a label takes one JSON file per folder")
    no_json = [f for f in image_folders if f not in json_folders]
    no_image = [f for f in json_folders if f not in image_folders]
    if no_json or no_image:
        lone = [next(iter(json_folders[f].values())) for f in no_image]
        raise ValueError(
            "params.images and the urls do not pair one to one by folder (a JSON file belongs to the images beside "
            f"it): {len(no_json)} image folder(s) without a JSON file [{_short(no_json)}], {len(no_image)} JSON "
            f"file(s) without images in their folder [{_short(lone)}]")
    files = [next(iter(json_folders[f].values())) for f in image_folders]
    first_image = next(iter(next(iter(image_folders.values())).values()))
    ny, nx, nz = _layout(io, first_image).shape
    grid = nz, ny, nx
    doc = _document(io, files[0])
    offer = f"The first JSON file, {files[0]}, has the keys {sorted(doc)}. {_offers(doc, grid)}"

    keys = params.get("keys")
    if (not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError(f"params.keys must list the JSON keys whose points are marked, in id order (the points of "
                         f"the first get id 1; no key twice); got {keys!r}. {offer}")
    order = params.get("order")
    if order not in ORDERS:
        raise ValueError(f"params.order must be one of {list(ORDERS)}, got {order!r}. It says which of a point's "
                         "first two values is the column (to the right) and which the row (down): 'column-row' is "
                         f"[column, row, plane] = [x, y, z], 'row-column' is [row, column, plane] = [y, x, z]. {offer}")
    first_index = params.get("first_index")
    if isinstance(first_index, bool) or not isinstance(first_index, int) or first_index < 0:
        raise ValueError(f"params.first_index must be a whole number >= 0, got {first_index!r}: the number the "
                         "files give the first row, the first column and the first plane (0 as Python and ImageJ "
                         "count, 1 as MATLAB does, 2 where the points were measured one voxel further on every "
                         "axis). The extents below can only rule a choice out; the pixels at the points decide "
                         f"between the others. {offer}")
    max_outside = params.get("max_outside", 0)
    if isinstance(max_outside, bool) or not isinstance(max_outside, int) or max_outside < 0:
        raise ValueError(f"params.max_outside must be a whole number >= 0, got {max_outside!r}")
    array = _Points(io, files, grid, keys, order, first_index, max_outside)
    array._marks(0)             # the first file's keys and points against the grid, before anything is read
    return array


def open_array(src: Source, io: IO) -> Array:
    if "images" in src.params:
        return _open_points(src, io)
    return _open_images(src, io)
