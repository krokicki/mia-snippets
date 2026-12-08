"""2-D image datasets of one HDF5 file, and the (N, 2) points tables stored beside them marked on their grid.

Written for the Foundry atom-locating benchmark `wei_atom.h5`: `raw/NNNN` images (float64 or uint16, 15 shapes),
`coords/NNNN` atom positions (x, y in pixels of `raw/NNNN`) and a pandas table `metadata/table` whose
`pixelsize_pm` column is each image's pixel size. See README.md.
"""
import re
from fnmatch import fnmatchcase
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-image-points-krokicki-72"
GLOB_CHARS = "*?["
TABLE = "metadata/table"     # the pandas (PyTables) frame that holds one row per image
TABLE_KEY, TABLE_PIXEL = "key", "pixelsize_pm"
PM_TO_NM = 1e-3
SHOWN = 12                   # names listed in an error before it is cut
Sel = int | slice
Kind = tuple[tuple[int, ...], str, float | None]     # (shape, dtype name, pixel size in pm)


class _Images:
    """The selected image datasets, one per z plane (`yx` for one), or the points of each marked on its grid."""

    def __init__(self, f: h5py.File, images: list[h5py.Dataset], pixel_pm: float | None,
                 marks: list[tuple[np.ndarray, np.ndarray]] | None, radius: int):
        self._f, self._images, self._marks, self._radius = f, images, marks, radius
        plane = tuple(int(n) for n in images[0].shape)
        self.axes = "yx" if len(images) == 1 else "zyx"
        self.shape = plane if len(images) == 1 else (len(images), *plane)
        if marks is None:
            self.dtype = np.dtype(images[0].dtype).newbyteorder("=")
            self.access = "chunk" if any(d.chunks for d in images) else "plane"
        else:   # ids restart on every plane; a plane is painted from points held in memory
            self.dtype = np.dtype(np.uint16 if max(len(rows) for rows, _ in marks) < 2 ** 16 else np.uint32)
            self.access = "plane"
        self.voxel_size_nm = None if pixel_pm is None else {"y": pixel_pm * PM_TO_NM, "x": pixel_pm * PM_TO_NM}

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        sel = {a: _index(region.get(a, slice(None)), n) for a, n in zip(self.axes, self.shape)}
        z = sel.get("z", 0)
        if isinstance(z, int):
            return self._plane(z, sel["y"], sel["x"])
        planes = [self._plane(k, sel["y"], sel["x"]) for k in range(z.start, z.stop, z.step)]
        if planes:
            return np.stack(planes)
        size = dict(zip(self.axes, self.shape))
        rest = [len(range(size[a])[sel[a]]) for a in "yx" if isinstance(sel[a], slice)]
        return np.zeros((0, *rest), self.dtype)

    def _plane(self, k: int, ys: Sel, xs: Sel) -> np.ndarray:
        if self._marks is None:     # h5py reads the hyperslab: the rows of a contiguous dataset, or its chunks
            return np.asarray(self._images[k][ys, xs]).astype(self.dtype, copy=False)
        (y0, y1, ystep, ypick), (x0, x1, xstep, xpick) = (_box(s) for s in (ys, xs))
        rows, cols = self._marks[k]
        return _paint(rows, cols, y0, y1, x0, x1, self._radius, self.dtype)[::ystep, ::xstep][ypick, xpick]


def _index(sel: Sel, n: int) -> Sel:
    """One axis selection as h5py takes it: a non-negative int, or a positive-step slice with stop >= start."""
    if isinstance(sel, slice):
        start, stop, step = sel.indices(n)
        if step < 1:
            raise ValueError(f"{NAME} reads only positive slice steps, got {sel}")
        return slice(start, max(start, stop), step)
    return range(n)[sel]        # IndexError when out of range, like numpy


def _box(sel: Sel) -> tuple[int, int, int, Sel]:
    """(first, end, step, what to take of the painted axis) for a normalised selection."""
    if isinstance(sel, slice):
        return sel.start, sel.stop, sel.step, slice(None)
    return sel, sel + 1, 1, 0


def _paint(rows: np.ndarray, cols: np.ndarray, y0: int, y1: int, x0: int, x1: int, radius: int,
           dtype: np.dtype) -> np.ndarray:
    """Rows y0..y1 and columns x0..x1 of the plane whose point k (0-based) lies in pixel (rows[k], cols[k]): 0,
    and k + 1 at that pixel, or on every pixel within `radius` of it that has no nearer point (the lower id of two
    equally near, so also of two points in one pixel)."""
    out = np.zeros((y1 - y0, x1 - x0), dtype)
    near = np.flatnonzero((rows >= y0 - radius) & (rows < y1 + radius) & (cols >= x0 - radius) & (cols < x1 + radius))
    if out.size == 0 or near.size == 0:
        return out
    if radius == 0:
        flat, first = np.unique((rows[near] - y0) * out.shape[1] + (cols[near] - x0), return_index=True)
        out.flat[flat] = near[first] + 1
        return out
    best = np.full(out.shape, radius * radius + 1, np.int64)     # squared distance to the nearest point so far
    for k in near.tolist():     # in id order, and only a strictly nearer point replaces one
        r, c = int(rows[k]), int(cols[k])
        ya, yb, xa, xb = max(r - radius, y0), min(r + radius + 1, y1), max(c - radius, x0), min(c + radius + 1, x1)
        d2 = (np.arange(ya, yb)[:, None] - r) ** 2 + (np.arange(xa, xb)[None, :] - c) ** 2
        window = (slice(ya - y0, yb - y0), slice(xa - x0, xb - x0))
        nearer = d2 < best[window]
        best[window][nearer] = d2[nearer]
        out[window][nearer] = k + 1
    return out


def _names(group: h5py.Group) -> str:
    """A group's member names for an error message. Link names only: no member's header is read."""
    names = sorted(group.keys())
    return ", ".join(names[:SHOWN]) + (f", ... ({len(names)} in all, the last {names[-1]})" if len(names) > SHOWN else "")


def _node(f: h5py.File, path: str, param: str) -> h5py.Group | h5py.Dataset:
    """The group or dataset at `path`; an error that lists the members of the last group reached otherwise."""
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in path.split("/") if p]:
        here = f"group {walked!r}" if walked else "the file's root"
        if isinstance(node, h5py.Dataset):
            raise ValueError(f"params.{param} {path!r}: {walked!r} is a dataset, not a group")
        if part not in node:
            raise ValueError(f"params.{param} {path!r}: {here} has no member {part!r}; it holds: {_names(node)}")
        node = node[part]
        walked = f"{walked}/{part}".lstrip("/")
    return node


def _select(f: h5py.File, key: str) -> list[tuple[str, h5py.Dataset]]:
    """(path, dataset) of the image datasets `key` stands for: the dataset at that path, or, when its last path
    component is an fnmatch pattern, the members of the group before it whose names match, sorted by name."""
    group_path, _, leaf = key.strip("/").rpartition("/")
    if any(ch in group_path for ch in GLOB_CHARS):
        raise ValueError(f"params.key {key!r}: only the last path component may be a pattern (e.g. 'raw/*')")
    if not any(ch in leaf for ch in GLOB_CHARS):
        node = _node(f, key, "key")
        if isinstance(node, h5py.Group):
            raise ValueError(f"params.key {key!r} is a group; name one of its datasets, or all of them as "
                             f"'{key.strip('/')}/*' when it is not the root; it holds: {_names(node)}")
        found = [(key.strip("/"), node)]
    else:
        group = _node(f, group_path, "key")
        if isinstance(group, h5py.Dataset):
            raise ValueError(f"params.key {key!r}: {group_path!r} is a dataset, not a group")
        names = sorted(n for n in group.keys() if fnmatchcase(n, leaf))
        if not names:
            raise ValueError(f"params.key {key!r}: no member of {group_path or 'the root'!r} matches {leaf!r}; "
                             f"it holds: {_names(group)}")
        found = [(f"{group_path}/{n}".lstrip("/"), group[n]) for n in names]
    for path, ds in found:
        if not isinstance(ds, h5py.Dataset) or ds.ndim != 2 or ds.dtype.kind not in "uif":
            what = f"a dataset of shape {list(ds.shape)} and dtype {ds.dtype}" if isinstance(ds, h5py.Dataset) else "a group"
            raise ValueError(f"params.key {key!r}: {path!r} is {what}; an image is a 2-D integer or float dataset "
                             "(rows = y, columns = x)")
    return found


def _pickled_names(text: bytes) -> list[str]:
    """The strings of a list that PyTables pickled into an attribute (protocol 0, which is text: one
    `V<string>` line per item), read as text. Nothing is unpickled."""
    return [m.decode("raw_unicode_escape") for m in re.findall(rb"(?m)^a?V(.*)$", text)]


def _pixel_sizes(f: h5py.File) -> dict[str, float]:
    """Image name -> pixel size in pm from the pandas frame at `metadata/table` (columns `key` and
    `pixelsize_pm`); empty when the file has no such table or the table lacks either column."""
    group = f.get(TABLE.split("/")[0])
    table = group.get(TABLE.split("/")[1]) if isinstance(group, h5py.Group) else None
    if not isinstance(table, h5py.Dataset) or table.dtype.names is None or table.ndim != 1:
        return {}
    where: dict[str, tuple[str, int, int]] = {}      # column -> (compound field, index in it, columns of the field)
    for field in table.dtype.names:
        kind = table.attrs.get(f"{field}_kind")      # pandas: the column names of this block of values
        if isinstance(kind, (bytes, str)):
            names = _pickled_names(kind.encode() if isinstance(kind, str) else bytes(kind))
            where.update({name: (field, i, len(names)) for i, name in enumerate(names)})
    if TABLE_KEY not in where or TABLE_PIXEL not in where:
        return {}
    rows = table[()]

    def column(name: str) -> np.ndarray | None:
        field, i, width = where[name]
        block = rows[field].reshape(len(rows), -1)
        return block[:, i] if block.shape[1] == width else None

    keys, sizes = column(TABLE_KEY), column(TABLE_PIXEL)
    if keys is None or sizes is None or keys.dtype.kind != "S" or sizes.dtype.kind != "f":
        return {}
    out: dict[str, float] = {}
    for k, v in zip(keys.tolist(), sizes.tolist()):
        if np.isfinite(v) and v > 0:
            out.setdefault(k.decode("utf-8", "replace").strip(), float(v))
    return out


def _describe(kind: Kind) -> str:
    shape, dtype, pixel = kind
    return f"shape {list(shape)} dtype {dtype} pixel_size_pm {'none' if pixel is None else f'{pixel:g}'}"


def _one_kind(key: str, found: list[tuple[str, h5py.Dataset]], pixels: dict[str, float],
              params: dict) -> tuple[list[tuple[str, h5py.Dataset]], float | None]:
    """The images that params.shape, params.dtype and params.pixel_size_pm leave, which must be of one shape,
    dtype and pixel size: an array has one of each. Otherwise an error that lists the kinds to choose from."""
    want_shape, want_dtype, want_pixel = params.get("shape"), params.get("dtype"), params.get("pixel_size_pm")
    if want_shape is not None and not (isinstance(want_shape, (list, tuple)) and len(want_shape) == 2
                                       and all(isinstance(n, int) and not isinstance(n, bool) for n in want_shape)):
        raise ValueError(f"params.shape must be [height, width] in pixels, got {want_shape!r}")
    if want_dtype is not None:
        try:
            want_dtype = np.dtype(want_dtype).name
        except TypeError as e:
            raise ValueError(f"params.dtype {want_dtype!r} is not a numpy dtype name such as 'float64'") from e
    if want_pixel is not None and (isinstance(want_pixel, bool) or not isinstance(want_pixel, (int, float))):
        raise ValueError(f"params.pixel_size_pm must be a number (picometres per pixel), got {want_pixel!r}")
    kinds: dict[Kind, list[tuple[str, h5py.Dataset]]] = {}
    for path, ds in found:
        kind = (tuple(int(n) for n in ds.shape), np.dtype(ds.dtype).name, pixels.get(path.rpartition("/")[2]))
        kinds.setdefault(kind, []).append((path, ds))
    kept = {kind: members for kind, members in kinds.items()
            if (want_shape is None or kind[0] == tuple(want_shape))
            and (want_dtype is None or kind[1] == want_dtype)
            and (want_pixel is None or (kind[2] is not None and abs(kind[2] - want_pixel) <= 1e-6 * abs(want_pixel)))}
    if len(kept) == 1:
        (kind, members), = kept.items()
        return members, kind[2]
    chosen = {k: v for k, v in (("shape", want_shape), ("dtype", want_dtype), ("pixel_size_pm", want_pixel))
              if v is not None}
    offered = kept or kinds
    listing = "; ".join(f"{len(members)} x {_describe(kind)} (first {members[0][0]})"
                        for kind, members in sorted(offered.items(), key=lambda t: (-len(t[1]), t[1][0][0])))
    if not kept:
        raise ValueError(f"params.key {key!r} with {chosen} selects none of its {len(found)} image datasets; "
                         f"they are: {listing}")
    raise ValueError(f"params.key {key!r}{f' with {chosen}' if chosen else ''} selects {sum(map(len, kept.values()))} "
                     f"image datasets of {len(kept)} kinds, and one array has one shape, dtype and pixel size. Set "
                     "params.shape, params.dtype and params.pixel_size_pm to one of them (one binding entry per "
                     f"kind), or name one dataset in params.key: {listing}")


def _marks(f: h5py.File, points: str, images: list[tuple[str, h5py.Dataset]]) -> list[tuple[np.ndarray, np.ndarray]]:
    """(row, column) pixel of every point of every image, in the order of the table's rows."""
    node = _node(f, points, "points")
    if isinstance(node, h5py.Dataset):
        if len(images) != 1:
            raise ValueError(f"params.points {points!r} is one dataset and params.key selects {len(images)} images; "
                             "name the group that holds one points dataset per image, under the image's name")
        tables = [(points.strip("/"), node)]
    else:
        tables = []
        for path, _ in images:
            leaf = path.rpartition("/")[2]
            if leaf not in node:
                raise ValueError(f"params.points {points!r}: the group has no points dataset {leaf!r} for image "
                                 f"{path!r}; it holds: {_names(node)}")
            tables.append((f"{points.strip('/')}/{leaf}", node[leaf]))
    out = []
    for (path, image), (where, table) in zip(images, tables):
        if not isinstance(table, h5py.Dataset) or table.ndim != 2 or table.shape[1] != 2 or table.dtype.kind not in "uif":
            what = f"a dataset of shape {list(table.shape)} and dtype {table.dtype}" if isinstance(table, h5py.Dataset) else "a group"
            raise ValueError(f"params.points: {where!r} is {what}; a points table is an (N, 2) numeric dataset, "
                             "one row per point, columns x, y in pixels of the image")
        xy = np.asarray(table[()], np.float64)
        if not np.isfinite(xy).all():
            raise ValueError(f"params.points: {where!r} has a row that is not two finite numbers "
                             f"(row {int(np.flatnonzero(~np.isfinite(xy).all(axis=1))[0])})")
        cols, rows = (np.floor(xy[:, i] + 0.5).astype(np.int64) for i in (0, 1))    # the pixel whose centre is nearest
        h, w = image.shape
        outside = np.flatnonzero((rows < 0) | (rows >= h) | (cols < 0) | (cols >= w))
        if outside.size:
            k = int(outside[0])
            raise ValueError(f"params.points: {outside.size} of the {len(xy)} points of {where!r} lie outside image "
                             f"{path!r} ({h} rows x {w} columns), the first is row {k}: x={xy[k, 0]:g} y={xy[k, 1]:g}. "
                             "The points are not in pixels of this image")
        out.append((rows, cols))
    return out


def _open(io: IO, url: str, whole: bool) -> h5py.File:
    if not whole:
        try:
            fh: BinaryIO = io.open(url)
            return h5py.File(fh, "r")
        except NeedsFetch:      # a deflated zip member, or a server without Range
            pass
    return h5py.File(io.fetch(url), "r", locking=False)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one HDF5 file, got {len(src.urls)} urls")
    key, points, radius = src.params.get("key"), src.params.get("points"), src.params.get("radius", 0)
    if not isinstance(key, str) or not key.strip("/"):
        raise ValueError(f"{NAME} needs params.key, the HDF5 path of an image dataset (e.g. 'raw/0000') or a "
                         "pattern over the datasets of one group (e.g. 'raw/*')")
    if points is not None and (not isinstance(points, str) or not points.strip("/")):
        raise ValueError(f"params.points must be the HDF5 path of the points group (e.g. 'coords'), got {points!r}")
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of pixels >= 0, got {radius!r}")
    if radius and points is None:
        raise ValueError("params.radius is the size of a point's mark: it needs params.points")
    # a pattern needs the header of every dataset it matches, and h5py's writers put each header beside its
    # data, all through the file: the file is staged whole, once, instead of block by block
    f = _open(io, src.urls[0], whole=any(ch in key for ch in GLOB_CHARS))
    try:
        images, pixel_pm = _one_kind(key, _select(f, key), _pixel_sizes(f), src.params)
        marks = None if points is None else _marks(f, points, images)
        return _Images(f, [ds for _, ds in images], pixel_pm, marks, radius)
    except BaseException:
        f.close()
        raise
