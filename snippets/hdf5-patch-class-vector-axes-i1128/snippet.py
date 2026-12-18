"""The per-patch class vector of an HDF5 file (a MATLAB v7.3 .mat included) as a label over the file's stack of
patches, whatever the rank of that stack: plane k is filled with the class of patch k.

Such a file holds its image patches as one dataset and the annotation as a second one with one number per
patch: `X`, float32, stored [204000, 64, 64, 3] (tile, 64, 64, RGB), and `Y`, float32 [204000], in
outoffocus2017_patches5Classification.h5 of Zenodo 1134848. The patches are read by
hdf5-zip-member-krokicki-134, with `axes: zyxc` there. This snippet reads the other dataset and presents it on
the grid that reader gives the stack, with the channel left out: zyx [204000, 64, 64].

It differs from hdf5-patch-class-vector-i740 in two things. The stack may have a channel dimension, anywhere:
`axes` is the storage order the paired raw is bound with, and the patch is its z. And a class the file numbers
0 keeps an id: `classes` lists the stored numbers in class id order and a plane holds the 1-based position of
its patch's number in that list, since 0 is "no class" to the harness.

The vector is read once, when the array is opened (816 kB for 204,000 patches); the stack is asked for its
shape only, and a read of a region touches no file.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-patch-class-vector-axes-i1128"
LISTED = 40                         # datasets, or class numbers, named in an error
MAX_PATCHES = 1 << 26               # a vector longer than this is not a per-patch class list read whole
MAX_WHOLE = 2 ** 53                 # beyond it a float64 no longer tells whole numbers apart
DEFAULT_AXES = "zyx"                # a rank 3 stack as hdf5-zip-member-krokicki-134 reads it by default
MATLAB_AXES = "zxy"                 # the same for a MATLAB variable: its dimensions are stored reversed
LETTERS = "czyx"


class _ClassPlanes:
    """The label: zyx, one plane per patch, every pixel of plane k the class id of patch k."""

    def __init__(self, ids: np.ndarray, height: int, width: int, access: str) -> None:
        self._ids = ids                         # one unsigned integer per patch
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(ids.size), height, width)
        self.dtype: np.dtype = ids.dtype
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = access

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        picked = self._ids[region.get("z", slice(None))]        # IndexError for a plane that is not there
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
    rows = [f"{ds.name.lstrip('/')} ({ds.dtype} {list(ds.shape)}{', MATLAB' if 'MATLAB_class' in ds.attrs else ''})"
            for ds in _numeric(f)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return (f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}. params.key is the one "
            "with one number per patch, params.patches the stack of patches it annotates")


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


def _grid(f: h5py.File, patches: object, axes: object, key: str, count: int) -> tuple[int, int]:
    """Height and width of a patch as hdf5-zip-member-krokicki-134 presents the stack `patches` when it is bound
    with `axes`, the letters of its dimensions in storage order: the patch is z. Refused unless z has one plane
    per number of the vector."""
    ds = _dataset(f, patches, "patches")
    stored = [int(n) for n in ds.shape]
    matlab = "MATLAB_class" in ds.attrs
    fits = [i for i, n in enumerate(stored) if n == count]      # the dimensions that can be the patch
    hint = (f"params.key {key!r} holds {count} numbers, and "
            + (f"dimension {' or '.join(str(i) for i in fits)} of the stack (counted from 0) is that long, so z "
               "goes there" if fits else "no dimension of the stack is that long, so this is not the stack it "
               "annotates") + f"; {_offers(f)}")
    if axes is None:
        if ds.ndim != 3:
            raise ValueError(f"params.axes is needed: params.patches {patches!r} is stored as {stored}"
                             f"{' (a MATLAB variable, its dimensions stored in reverse)' if matlab else ''}, rank "
                             f"{ds.ndim}, and only a rank 3 stack has a default order ({DEFAULT_AXES!r}, "
                             f"{MATLAB_AXES!r} for a MATLAB variable). Give one letter of {LETTERS!r} per stored "
                             "dimension, the order the paired raw is bound with (its `axes`): z the patch, y and "
                             f"x a patch's rows and columns, c the channel, e.g. 'zyxc' for [patches, height, "
                             f"width, channels]. {hint}")
        axes = MATLAB_AXES if matlab else DEFAULT_AXES
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(LETTERS) or not {"z", "y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit params.patches {patches!r}, stored as {stored}: it "
                         f"takes {ds.ndim} different letters of {LETTERS!r}, one per stored dimension, with z "
                         f"(the patch), y and x among them. {hint}")
    if stored[axes.index("z")] != count:
        raise ValueError(f"params.axes {axes!r} puts z, the patch, on dimension {axes.index('z')} of "
                         f"params.patches {patches!r}, stored as {stored}: that is {stored[axes.index('z')]} "
                         f"planes. {hint}")
    return stored[axes.index("y")], stored[axes.index("x")]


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


def _ids(numbers: np.ndarray, key: str, classes: object) -> np.ndarray:
    """The vector as class ids: for each patch the 1-based position of its number in `classes`, in the smallest
    of uint8, uint16 and uint32 that holds the last. Refused: a number that is not whole, and a `classes` that
    is not exactly the numbers the vector holds."""
    holds = _holds(numbers)
    as_float = numbers.astype(np.float64)
    if not bool(np.all(np.isfinite(as_float) & (np.abs(as_float) <= MAX_WHOLE) & (as_float == np.floor(as_float)))):
        raise ValueError(f"dataset {key!r} holds numbers that are not class numbers (whole numbers): {holds}. It "
                         "is not a per-patch class vector this snippet can present as a label")
    whole = as_float.astype(np.int64)
    present, position = np.unique(whole, return_inverse=True)
    stored = [int(v) for v in present]
    listed = classes if isinstance(classes, (list, tuple)) else [classes]
    named = [int(v) if isinstance(v, float) and v.is_integer() else v for v in listed]   # 3.0, through JSON
    zero = (" The file numbers a class 0 and 0 is 'no class' to the harness, which is why ids are positions in "
            "this list, from 1: stored 0 is not id 0" if 0 in stored else "")
    if (classes is None or not named or len(set(named)) != len(named)
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in named)):
        raise ValueError(f"params.classes is needed, the numbers that dataset {key!r} holds, each once, in class "
                         f"id order, as a list of whole numbers (got {classes!r}): a plane holds the 1-based "
                         f"position of its patch's number in the list. The dataset holds {holds}. Name exactly "
                         f"these, {stored} in the file's order (stored {stored[0]} is then id 1), with the source "
                         f"of what each number means in the binding's reasons: the file names no class.{zero}")
    if sorted(named) != stored:
        unnamed = sorted(set(stored) - set(named))
        absent = sorted(set(named) - set(stored))
        raise ValueError(f"params.classes {named} is not what dataset {key!r} holds, {holds}"
                         f"{f'; in the file and not named: {unnamed}' if unnamed else ''}"
                         f"{f'; named and on no patch: {absent}' if absent else ''}. Name exactly {stored}, in "
                         "class id order; a class list that differs from the file's numbers is not confirmed by "
                         f"the file.{zero}")
    id_of = np.array([named.index(v) + 1 for v in stored], dtype=np.uint32)     # per stored number, its id
    ids = id_of[position.ravel()]
    for dtype in (np.uint8, np.uint16):
        if len(named) <= np.iinfo(dtype).max:
            return ids.astype(dtype)
    return ids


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
        height, width = _grid(f, src.params.get("patches"), src.params.get("axes"), str(key), int(numbers.size))
    return _ClassPlanes(_ids(numbers, str(key), src.params.get("classes")), height, width, access)
