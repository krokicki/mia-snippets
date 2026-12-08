"""One HDF5 dataset (chosen by `key`) from a zip member or a plain URL, read with h5py and handed on in czyx order.

Supersedes hdf5-zip-member and opens every file as it does (io.open with h5py's file-object driver; io.fetch for
a deflated member or a server without Range). What it adds is for datasets whose storage order is not the order
their raw is read in, as a MATLAB v7.3 file's are (a MIB `.model` is one):

- the array is always presented with its axes in czyx order, and `read` returns its block in that order.
  hdf5-zip-member returned the stored order, so a dataset bound `axes: zxy` came back as (x, y) blocks, which a
  crop job takes for (y, x): every label crop was transposed;
- a MATLAB variable (a dataset with the `MATLAB_class` attribute) defaults to MATLAB's order, written reversed:
  (row, column) is stored `xy` and (row, column, slice) `zxy`;
- `flip` names axes whose index runs the other way from the paired raw's, e.g. `y` for a model drawn in a viewer
  that shows the raw MRC's first stored row at the bottom.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

CANONICAL = "czyx"                               # the order every array is presented in
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # storage order by rank, unless params.axes says otherwise
MATLAB_AXES = {2: "xy", 3: "zxy"}                # the same for a MATLAB variable: its dimensions are stored reversed
UM_TO_NM = 1e3
LISTED = 40                                      # datasets named in an error


class _Dataset:
    def __init__(self, f: h5py.File, key: str | None, access: str, axes: str | None, flip: str,
                 element_size: bool) -> None:
        self._f = f
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key is required, the HDF5 path of the dataset to read; {_offers(f)}")
        ds = f.get(key)
        if not isinstance(ds, h5py.Dataset):
            raise KeyError(f"no dataset {key!r} in the file; {_offers(f)}")
        if ds.dtype.kind not in "biuf":
            raise ValueError(f"dataset {key!r} is {ds.dtype} (references, text or a compound), not an array of "
                             f"numbers; {_offers(f)}")
        self._ds = ds
        stored_shape = tuple(int(n) for n in ds.shape)
        matlab = "MATLAB_class" in ds.attrs
        if axes is None:
            axes = (MATLAB_AXES if matlab else DEFAULT_AXES).get(ds.ndim)
            if axes is None:
                raise ValueError(f"dataset {key!r} has rank {ds.ndim} {list(stored_shape)}"
                                 f"{' (a MATLAB variable, its dimensions stored in reverse)' if matlab else ''}; set "
                                 "params.axes (one czyx letter per dimension in storage order, with a reason in the "
                                 "binding)")
        if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
                or not set(axes) <= set(CANONICAL) or not {"y", "x"} <= set(axes)):
            raise ValueError(f"params.axes {axes!r} does not fit dataset {key!r}, stored as {list(stored_shape)}: it "
                             f"takes {ds.ndim} different letters of {CANONICAL!r}, y and x among them, one per "
                             "dimension in storage order")
        if not isinstance(flip, str) or len(set(flip)) != len(flip) or not set(flip) <= set(axes):
            raise ValueError(f"params.flip {flip!r} does not fit dataset {key!r}: it takes letters of the dataset's "
                             f"axes, each once; the axes are {axes!r} (stored as {list(stored_shape)})")
        self._stored, self._flip = axes, flip
        self.axes: str = "".join(a for a in CANONICAL if a in axes)
        self.shape: tuple[int, ...] = tuple(stored_shape[axes.index(a)] for a in self.axes)
        self.dtype: np.dtype = np.dtype(ds.dtype)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(ds, axes) if element_size else None

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index: list[int | slice] = []
        kept: list[str] = []            # the axes the block keeps, in storage order
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self._stored, self._ds.shape):
            sel, backwards = _index(region.get(a, slice(None)), int(n), a in self._flip)
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])[tuple(undo)]
        return np.array(block.transpose([kept.index(a) for a in CANONICAL if a in kept]), order="C")


def _index(sel: int | slice, n: int, flipped: bool) -> tuple[int | slice, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for. `flipped`: index i is stored at
    n - 1 - i."""
    if not isinstance(sel, slice):
        i = range(n)[sel]           # IndexError when out of range, like numpy
        return (n - 1 - i if flipped else i), False
    r = range(n)[sel]
    if flipped:
        r = range(n - 1 - r.start, n - 1 - r.stop, -r.step)
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


def _offers(f: h5py.File) -> str:
    """The datasets a binding can name as `key`: every array of numbers, with its dtype and stored shape."""
    rows: list[str] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        # '#refs#' is where MATLAB keeps the cells its variables refer to, not variables
        if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and not name.startswith("#refs#"):
            rows.append(f"{name} ({obj.dtype} {list(obj.shape)})")

    f.visititems(visit)
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _voxel_size(ds: h5py.Dataset, axes: str) -> dict[str, float] | None:
    """`element_size_um` (ImageJ HDF5 / ilastik convention: µm per spatial dimension, in storage order) on the
    dataset, else on the file root; None when absent or when its length does not match the spatial axes."""
    spatial = [a for a in axes if a in "zyx"]
    for attrs in (ds.attrs, ds.file.attrs):
        if "element_size_um" in attrs:
            vals = [float(v) for v in np.ravel(attrs["element_size_um"])]
            if len(vals) == len(spatial) and all(v > 0 for v in vals):
                return {a: v * UM_TO_NM for a, v in zip(spatial, vals)}
            return None
    return None


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"hdf5-zip-member-krokicki-94 reads one file, got {len(src.urls)} urls")
    try:
        fh: BinaryIO = io.open(src.urls[0])
        f, access = h5py.File(fh, "r"), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        path: Path = io.fetch(src.urls[0])
        f, access = h5py.File(path, "r", locking=False), "file"
    return _Dataset(f, src.params.get("key"), access, src.params.get("axes"), src.params.get("flip", ""),
                    not src.params.get("ignore_element_size_um", False))
