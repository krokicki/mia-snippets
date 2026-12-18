"""The per-patch class vector of an HDF5 file (a MATLAB v7.3 .mat included) as a label over the file's stack of
patches: plane k is filled with the class number of patch k.

Such a file holds its image patches as one rank 3 dataset, one patch per plane (`allData`, uint16, stored
[21777, 97, 97] in spineDetectionDataset_25June2022.mat of Zenodo 6985022), and the annotation as a second
dataset with one number per patch (`allTraining`, float64, stored [21777, 1]). The patches are read by
hdf5-zip-member-krokicki-134. This snippet reads the other dataset and presents it on the patches' grid, zyx
[21777, 97, 97], so that it pairs with them: the class number of patch k, a float in the file, over the whole of
plane k as an unsigned integer. That is how jpeg-tile-class-csv-i290 paints a tile's class over its tile.

The file does not name its classes, so the binding states the numbers it expects (`values`) and the snippet
refuses a file that holds others; left out, the error lists the numbers the file holds and how many patches
have each. The vector is read once, when the array is opened (174 kB for 21777 patches); a read of a region
touches no file.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-patch-class-vector-i740"
LISTED = 40                 # datasets, or class numbers, named in an error
MAX_PATCHES = 1 << 26       # a vector longer than this is not a per-patch class list this snippet reads whole
MAX_CLASS = 2 ** 32 - 1     # class numbers are presented in uint8, uint16 or uint32


class _ClassPlanes:
    """The label: zyx, one plane per patch, every pixel of plane k the class number of patch k."""

    def __init__(self, classes: np.ndarray, height: int, width: int, access: str) -> None:
        self._classes = classes                 # one unsigned integer per patch
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(classes.size), height, width)
        self.dtype: np.dtype = classes.dtype
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = access

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picked = self._classes[region.get("z", slice(None))]    # IndexError for a plane that is not there
        sides: list[int] = []                                   # the lengths of y and x that the block keeps
        for a, n in zip("yx", self.shape[1:]):
            sel = region.get(a, slice(None))
            if isinstance(sel, slice):
                sides.append(len(range(n)[sel]))
            else:
                range(n)[sel]                                   # IndexError, as numpy raises it
        if picked.ndim == 0:
            return np.full(sides, picked, dtype=self.dtype)
        column = picked.reshape((picked.size,) + (1,) * len(sides))
        return np.array(np.broadcast_to(column, (picked.size, *sides)), order="C")


def _numeric(f: h5py.File) -> list[h5py.Dataset]:
    """The datasets a binding can name: every array of numbers in the file."""
    found: list[h5py.Dataset] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        # '#refs#' is where MATLAB keeps the cells its variables refer to, not variables
        if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and not name.startswith("#refs#"):
            found.append(obj)

    f.visititems(visit)
    return found


def _offers(f: h5py.File) -> str:
    """The file's numeric datasets, each with its dtype and stored shape, as an error names them."""
    rows = [f"{ds.name.lstrip('/')} ({ds.dtype} {list(ds.shape)})" for ds in _numeric(f)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return (f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}. params.key is the one "
            "with one number per patch, params.patches the rank 3 stack of patches it annotates")


def _dataset(f: h5py.File, name: object, param: str) -> h5py.Dataset:
    if not isinstance(name, str) or not name:
        raise ValueError(f"params.{param} is needed, the HDF5 path of a dataset (got {name!r}); {_offers(f)}")
    ds = f.get(name)
    if not isinstance(ds, h5py.Dataset):
        raise KeyError(f"params.{param}: no dataset {name!r} in the file; {_offers(f)}")
    if ds.dtype.kind not in "biuf":
        raise ValueError(f"params.{param}: dataset {name!r} is {ds.dtype} (references, text or a compound), not an "
                         f"array of numbers; {_offers(f)}")
    return ds


def _grid(f: h5py.File, patches: object, key: str, count: int) -> tuple[int, int]:
    """Height and width of a patch as hdf5-zip-member-krokicki-134 presents the stack `patches`: its first stored
    dimension is the patch (z), the other two are y, x, or x, y for a MATLAB variable, whose dimensions are
    stored reversed. Refused unless it has one plane per number of the vector."""
    ds = _dataset(f, patches, "patches")
    stored = [int(n) for n in ds.shape]
    if ds.ndim != 3 or stored[0] != count:
        raise ValueError(f"params.patches {patches!r} is stored as {stored}, and params.key {key!r} holds {count} "
                         f"numbers: the stack of patches is a rank 3 dataset whose first stored dimension is the "
                         f"patch, [{count}, <side>, <side>] here; {_offers(f)}")
    y, x = (stored[2], stored[1]) if "MATLAB_class" in ds.attrs else (stored[1], stored[2])
    return y, x


def _vector(f: h5py.File, key: object) -> np.ndarray:
    """The dataset `key` as stored, flat: one number per patch."""
    ds = _dataset(f, key, "key")
    stored = [int(n) for n in ds.shape]
    if ds.size == 0 or ds.size != max(stored) or ds.size > MAX_PATCHES:
        raise ValueError(f"params.key {key!r} is stored as {stored}: not a vector with one number per patch (one "
                         f"dimension of at most {MAX_PATCHES}, the others 1); {_offers(f)}")
    return np.asarray(ds[()]).ravel()


def _holds(numbers: np.ndarray) -> str:
    """The distinct numbers of the vector, each with the patches that have it, as an error names them."""
    found, counts = np.unique(numbers, return_counts=True)      # NaNs come last, as one entry
    rows = [f"{v:g} (x{n})" for v, n in zip(found.tolist(), counts.tolist())]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"{len(rows)} distinct numbers, each with the patches that have it: {', '.join(rows[:LISTED])}{more}"


def _classes(numbers: np.ndarray, key: str, values: object) -> np.ndarray:
    """The vector as unsigned integers, in the smallest of uint8, uint16 and uint32 that holds its largest.
    Refused: a number that is not a whole number from 0 to 2^32 - 1, and a vector that does not hold exactly
    the numbers `values` names."""
    holds = _holds(numbers)
    as_float = numbers.astype(np.float64)
    if not bool(np.all(np.isfinite(as_float) & (as_float >= 0) & (as_float <= MAX_CLASS)
                       & (as_float == np.floor(as_float)))):
        raise ValueError(f"dataset {key!r} holds numbers that are not class numbers (whole, from 0 to {MAX_CLASS}): "
                         f"{holds}. It is not a per-patch class vector this snippet can present as a label")
    classes = as_float.astype(np.uint32)
    present = [int(v) for v in np.unique(classes)]
    listed = values if isinstance(values, (list, tuple)) else [values]
    named = [int(v) if isinstance(v, float) and v.is_integer() else v for v in listed]   # 3.0, through JSON
    if (values is None or not named or len(set(named)) != len(named)
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in named)):
        raise ValueError(f"params.values is needed, the class numbers that dataset {key!r} holds, each once, as a "
                         f"list of whole numbers (got {values!r}). The dataset holds {holds}. Name exactly these, "
                         f"{present}, with the source of what each number means in the binding's reasons: the file "
                         "names no class")
    if sorted(named) != present:
        unnamed = sorted(set(present) - set(named))
        absent = sorted(set(named) - set(present))
        raise ValueError(f"params.values {sorted(named)} is not what dataset {key!r} holds, {holds}"
                         f"{f'; in the file and not named: {unnamed}' if unnamed else ''}"
                         f"{f'; named and on no patch: {absent}' if absent else ''}. Name exactly {present}; a class "
                         "list that differs from the file's numbers is not confirmed by the file")
    for dtype in (np.uint8, np.uint16):
        if present[-1] <= np.iinfo(dtype).max:
            return classes.astype(dtype)
    return classes


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses (a MATLAB v5 file, or one cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}. A MATLAB file older than v7.3 is not "
                      "HDF5 (its first bytes say 'MATLAB 5.0 MAT-file') and is not read by this snippet") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, the one that holds the patches and their class vector, got "
                         f"{len(src.urls)} urls")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    with f:
        key = src.params.get("key")
        numbers = _vector(f, key)
        height, width = _grid(f, src.params.get("patches"), str(key), int(numbers.size))
    return _ClassPlanes(_classes(numbers, str(key), src.params.get("values")), height, width, access)
