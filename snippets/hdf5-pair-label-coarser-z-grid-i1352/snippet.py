"""One zyx dataset of an HDF5 file by range, alone or as one of a pair of files that are one field on two grids:
an image and a label volume that keeps one plane for every `z_step` of the image, and may be a few rows or
columns short of it.

Written for hf-pytc-bvem-blood-vessel-segmentation (pytc/BvEM on Hugging Face), whose files each hold one
gzip-chunked dataset `main` without attributes:

    mouse_microns-phase2_256-320nm_crop.h5         2495 x 3571 x  5145 uint8   image, 19.6 GB
    mouse_microns-phase2_256-320nm_crop_bv_v4.h5    624 x 3570 x  5144 uint8   vessel mask
    human_h01_256-264nm_crop.h5                     661 x 7752 x 13500 uint8   image, 39.9 GB
    human_h01_256-1056nm_bv_gt_crop_cc.h5           166 x 7752 x 13500 uint16  vessel ids
    macaque_mpi_176-240nm.h5, .._bv_gt_cc.h5        450 x 1271 x   995 uint8   image and ids on one grid

One url: the dataset as stored. Two urls, the file to present and then the other of its pair: both arrays are
the voxels the two files share. Voxel (r, y, x) of the file with fewer planes (the coarser) lies on voxel
(r * z_step + z_shift, y + y_shift, x + x_shift) of the other (the finer). The coarser file first: its stored
voxels that have a voxel in the finer. The finer file first: the stored planes, rows and columns the coarser
has a voxel on, so an image is cut to the planes that were annotated and the planes between, which nobody
annotated, are in neither array. No voxel is made up and none is interpolated. Of the second url only the
header is read.

Nothing walks the file: a dataset is opened by its key, and the datasets an error lists are found by opening
the groups' members one at a time. h5py's `visit`/`visititems` ask HDF5 for every object's metadata size, which
reads the whole chunk index of a dataset: 1.1 GB of range requests into the mouse image before it was stopped.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-pair-label-coarser-z-grid-i1352"
AXES = "zyx"
WORDS = {"z": "planes", "y": "rows", "x": "columns"}
SHIFTS = ("z_shift", "y_shift", "x_shift")
LISTED = 40                 # datasets named in an error
DEPTH = 8                   # groups below the root that an error looks into
CHOICES = 9                 # shifts listed in an error
CHUNK_CACHE = 64 << 20      # bytes of decoded chunks HDF5 keeps per dataset (its default holds one or two of these)


class _Volume:
    """The dataset on a grid: per axis the stored index of the array's index 0, the stored indices from one
    index of the array to the next, and the array's length."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, grid: list[tuple[int, int, int]], access: str) -> None:
        self._f, self._ds, self._grid = f, ds, grid
        self.axes: str = AXES
        self.shape: tuple[int, ...] = tuple(n for _, _, n in grid)
        self.dtype: np.dtype = np.dtype(ds.dtype)
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index: list[int | slice] = []
        undo: list[slice] = []          # per axis the block keeps: reverse what was read forwards
        for a, (first, step, n) in zip(AXES, self._grid):
            sel = region.get(a, slice(None))
            if not isinstance(sel, slice):
                index.append(first + range(n)[sel] * step)      # IndexError when out of range, like numpy
                continue
            r = range(n)[sel]
            if len(r) == 0:
                index.append(slice(0, 0))
                undo.append(slice(None))
                continue
            lo, hi = (r[0], r[-1]) if r.step > 0 else (r[-1], r[0])
            index.append(slice(first + lo * step, first + hi * step + 1, abs(r.step) * step))
            undo.append(slice(None) if r.step > 0 else slice(None, None, -1))
        return np.array(np.asarray(self._ds[tuple(index)])[tuple(undo)], order="C")


def _whole(value: object) -> int | None:
    """A param as a whole number, or None when it is not one (1.0 counts: a binding that went through JSON)."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _kept(fine: int, coarse: int, step: int, shift: int) -> tuple[int, int]:
    """The coarser file's indices lo..hi-1 along one axis whose voxel r * step + shift lies in the finer."""
    return max(0, -(shift // step)), min(coarse, (fine - 1 - shift) // step + 1)


def _keeps(axis: str, fine: int, coarse: int, step: int, shift: int) -> str:
    """What one shift keeps and leaves out along one axis, for an error to say."""
    lo, hi = _kept(fine, coarse, step, shift)
    w = WORDS[axis]
    if hi <= lo:
        return f"{axis}_shift {shift}: no {w} in common"
    first, last = lo * step + shift, (hi - 1) * step + shift
    said = [f"{axis}_shift {shift}: {hi - lo} {w}, the coarser file's {lo}..{hi - 1} on the finer's {first}"
            + (f", {first + step}, .. {last}" if step > 1 and hi - lo > 2 else f"..{last}" if hi - lo > 1 else "")]
    if lo or hi < coarse:
        said.append(f"the coarser's first {lo} and last {coarse - hi} have none in the finer")
    if first >= step or fine - 1 - last >= step:
        said.append(f"the finer's first {first} and last {fine - 1 - last} have none in the coarser")
    return ", ".join(said)


def _step(value: object, fine: int, coarse: int, pair: str) -> int:
    """params.z_step: how many planes the finer file has for one of the coarser. No file states it."""
    k = _whole(value)
    if k is not None and k >= 1:
        return k
    fits = [s for s in range(1, fine + 1) if fine // s <= coarse <= -(-fine // s)]
    if fits:
        offers = "; ".join(f"z_step {s}: {fine} planes at one in {s} are "
                           f"{' or '.join(str(c) for c in sorted({fine // s, -(-fine // s)}))}" for s in fits[:CHOICES])
        offers = f"The steps at which the plane counts cover each other: {offers}"
    else:
        near = sorted({max(1, fine // coarse), -(-fine // coarse)})
        offers = ("No whole step gives the coarser file's count: "
                  + "; ".join(f"z_step {s} would give {fine // s} or {-(-fine // s)}" for s in near))
    why = "params.z_step is needed with two urls" if value is None else f"params.z_step {value!r} is not a whole number from 1"
    return _raise(f"{why}: how many planes the file with more planes has for one plane of the other; {pair}, "
                  f"{fine / coarse:.3f} planes for one. {offers}. No file states the step: take it from the "
                  "record or the file names (a z voxel size of each) and give that as the reason")


def _shift(value: object, axis: str, fine: int, coarse: int, step: int, pair: str) -> int:
    """params.<axis>_shift: the index in the finer file of the coarser file's index 0. 0 where the two cover each
    other; where they do not, no file says which voxels have none in the other file, and the binding has to."""
    w = WORDS[axis]
    s = _whole(value)
    if value is None and coarse == -(-fine // step):
        return 0
    if s is not None:
        lo, hi = _kept(fine, coarse, step, s)
        if hi > lo:
            return s
    slack = fine - 1 - (coarse - 1) * step      # the largest shift at which every coarse index is in the finer
    span = range(min(0, slack), max(0, slack) + 1)
    shown = list(span) if len(span) <= CHOICES else [*span[:CHOICES - 2], span[-1]]
    offers = "; ".join(_keeps(axis, fine, coarse, step, t) for t in shown)
    more = f" (and every shift between {shown[-2]} and {shown[-1]})" if len(span) > CHOICES else ""
    within = ("every one of the coarser file's" if slack >= 0 else "every one of the finer file's")
    why = (f"params.{axis}_shift is needed" if value is None else
           f"params.{axis}_shift {value!r} is not a whole number that leaves the two files {w} in common")
    at = f"index r * {step} + {axis}_shift" if step > 1 else f"index r + {axis}_shift"
    return _raise(f"{why}: {pair}, and {coarse} {w}"
                  f"{f' at one in {step}' if step > 1 else ''} do not cover {fine}. Index r of the coarser file "
                  f"lies on {at} of the finer, and no file states the shift. The shifts at which {within} "
                  f"{w} lie in the other file{more}: {offers}. Other whole numbers are taken too and keep fewer. "
                  "Measure the label against the image (README) and give the numbers as the reason; the same "
                  "value goes in the label's and the raw's params")


def _raise(message: str) -> int:
    raise ValueError(message)


def _grid(first: tuple[int, ...], second: tuple[int, ...], params: dict, names: tuple[str, str]
          ) -> list[tuple[int, int, int]]:
    """The first url's dataset on the voxels the two files share: per axis (stored index of index 0, stored
    indices per index, length). The finer file is the one with more planes (then rows, then columns)."""
    first_is_fine = first >= second
    fine, coarse = (first, second) if first_is_fine else (second, first)
    fname, cname = names if first_is_fine else names[::-1]
    pair = (f"the finer file {fname} is zyx {list(fine)} and the coarser {cname} is zyx {list(coarse)}")
    step = _step(params.get("z_step"), fine[0], coarse[0], pair)
    if fine[0] == coarse[0] and step != 1:
        raise ValueError(f"params.z_step {step} does not fit: {pair}, the same number of planes, so neither holds "
                         "one plane for several of the other; z_step is 1 for them")
    if fine == coarse and step == 1:
        if any(params.get(name) not in (None, 0) for name in SHIFTS):
            raise ValueError(f"both files are zyx {list(fine)} and z_step is 1: they are bound as one grid, and "
                             f"{', '.join(SHIFTS)} are left out (which file a shift would count from is not "
                             "defined between two of one shape)")
        return [(0, 1, n) for n in first]
    grid: list[tuple[int, int, int]] = []
    for i, (axis, k) in enumerate(zip(AXES, (step, 1, 1))):
        shift = _shift(params.get(f"{axis}_shift"), axis, fine[i], coarse[i], k, pair)
        lo, hi = _kept(fine[i], coarse[i], k, shift)
        grid.append((lo * k + shift, k, hi - lo) if first_is_fine else (lo, 1, hi - lo))
    return grid


def _numeric(group: h5py.Group, prefix: str, found: list[str], depth: int) -> list[str]:
    """The datasets a binding can name as `key`, each with dtype and stored shape. The members are opened one
    by one: `visititems` would read every dataset's chunk index (module docstring)."""
    for name in group:
        if len(found) > LISTED:
            break
        try:
            obj = group[name]
        except (KeyError, OSError, RuntimeError):      # a link that leads nowhere
            continue
        if isinstance(obj, h5py.Dataset):
            if obj.dtype.kind in "biuf":
                found.append(f"{prefix}{name} ({obj.dtype} {list(obj.shape)})")
        elif isinstance(obj, h5py.Group) and depth < DEPTH:
            _numeric(obj, f"{prefix}{name}/", found, depth + 1)
    return found


def _offers(f: h5py.File) -> str:
    rows = _numeric(f, "", [], 0)
    more = " and more" if len(rows) > LISTED else ""
    return f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _dataset(f: h5py.File, key: object, param: str, name: str) -> h5py.Dataset:
    """The dataset `key` of the file, or the file's one array of numbers when no key is given; it is a volume."""
    if key is None:
        rows = _numeric(f, "", [], 0)
        if len(rows) != 1:
            raise ValueError(f"params.{param} is needed, the HDF5 path of the dataset to read in {name}: the file "
                             f"holds {'more than ' if len(rows) > LISTED else ''}{min(len(rows), LISTED)} arrays "
                             f"of numbers, and only a file with exactly one is read without it; {_offers(f)}")
        key = rows[0].rsplit(" (", 1)[0]
    if not isinstance(key, str) or not key:
        raise ValueError(f"params.{param} {key!r} is not the HDF5 path of a dataset in {name}; {_offers(f)}")
    try:
        ds = f[key]
    except (KeyError, OSError, RuntimeError):
        ds = None
    if not isinstance(ds, h5py.Dataset):
        raise KeyError(f"no dataset {key!r} (params.{param}) in {name}; {_offers(f)}")
    if ds.dtype.kind not in "biuf":
        raise ValueError(f"dataset {key!r} of {name} is {ds.dtype} (references, text or a compound), not an array "
                         f"of numbers; {_offers(f)}")
    if ds.ndim != 3 or 0 in ds.shape:
        raise ValueError(f"dataset {key!r} of {name} is stored as {list(ds.shape)}: {NAME} reads a volume of three "
                         f"dimensions, taken as z, y, x in storage order; {_offers(f)}")
    return ds


def _open(io: IO, url: str) -> tuple[h5py.File, str]:
    """The file opened by h5py, by range where the host and the container allow it, and what a read then costs."""
    try:
        fh: BinaryIO = io.open(url)
        try:
            return h5py.File(fh, "r", rdcc_nbytes=CHUNK_CACHE), "chunk"
        except OSError as e:
            raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        try:
            return h5py.File(path, "r", locking=False, rdcc_nbytes=CHUNK_CACHE), "file"
        except OSError as e:
            raise OSError(f"{url} ({path.stat().st_size} bytes as fetched) is not an HDF5 file that h5py can "
                          f"open: {e}") from e


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rstrip("/").rsplit("/", 1)[-1] or url


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    params = src.params
    if len(urls) not in (1, 2):
        raise ValueError(f"{NAME} takes one url (a dataset as stored) or two (the file to present, then the other "
                         f"file of its pair), got {len(urls)}")
    if len(urls) == 1:
        given = [name for name in ("other_key", "z_step", *SHIFTS) if params.get(name) is not None]
        if given:
            raise ValueError(f"params {', '.join(given)} place a file against the other file of its pair, which is "
                             "the second url; there is one url. Add the other file as the second url, or leave "
                             "them out to read the dataset as stored")
    f, access = _open(io, urls[0])
    try:
        ds = _dataset(f, params.get("key"), "key", _name(urls[0]))
        grid = [(0, 1, int(n)) for n in ds.shape]
        if len(urls) == 2:
            g, _ = _open(io, urls[1])
            try:
                other = _dataset(g, params.get("other_key", params.get("key")), "other_key", _name(urls[1]))
                second = tuple(int(n) for n in other.shape)
            finally:
                g.close()
            grid = _grid(tuple(int(n) for n in ds.shape), second, params, (_name(urls[0]), _name(urls[1])))
    except Exception:
        f.close()
        raise
    return _Volume(f, ds, grid, access)
