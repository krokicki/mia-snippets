"""One HDF5 dataset from a zip member or a plain URL, read with h5py and handed on in czyx order; a mask that the
file stores as floats is presented as integers, and one channel of a dataset with a channel axis as an array
without it.

Written for the labels of zenodo-14927582 (HRTEM images of cobalt oxide nanocrystals), which no reader of plain
HDF5 datasets could hand on as labels:

- `training_labels.h5` `/labels` is float64, stored (256, 512, 512, 2): a stack of 256 patches of 512 x 512 with
  two values per pixel, one per class, each 0.0 or 1.0 and the two adding up to 1 at every pixel looked at.
  Channel 1 is 1 on the nanocrystals and channel 0 is 1 on the film around them (README: what was measured);
- `Segmented_images.zip::<condition>_segmented_images.h5` `/labels` is float64, stored (n, 4096, 4096): the
  network's mask for each of the n micrographs of `TEM_images.zip::<condition>_TEM_images.h5`, 0.0 or 1.0
  (Co0_2, n = 5, was read).

A label is of an integer type (SPEC section 2), so:

- `ids: true` presents a float dataset as int32, each value unchanged. Every value a read returns is checked: one
  that is not a whole number (a fraction, NaN, an infinity) or that int32 does not hold is refused with the
  values that were met, never rounded;
- `channel: k` presents index k of the dataset's c axis as the whole array, which then has no c. A label needs
  it where the dataset has a c axis, and a missing or unfitting one is refused with what each channel holds
  (its values and the share of its pixels that are not 0, counted on a few planes), which is what the choice
  rests on, the file naming no channel.

Without either param a dataset is returned as stored, so the same snippet reads the float images beside the
masks.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-float-mask-channel-i1078"
CANONICAL = "czyx"                               # the order every array is presented in
DEFAULT_AXES = {2: "yx", 3: "zyx", 4: "czyx"}   # storage order by rank, unless params.axes says otherwise
MATLAB_AXES = {2: "xy", 3: "zxy"}                # the same for a MATLAB variable: its dimensions are stored reversed
UM_TO_NM = 1e3
LISTED = 40                                      # datasets named in an error
IDS = np.dtype("int32")                          # what a float dataset is presented as under params.ids
MEASURED_PLANES = 5                              # a channel error counts this many planes, evenly spaced along z,
MEASURED_EDGE = 512                              # the central window of this edge of each,
MEASURED_CHANNELS = 16                           # of this many channels at most,
VALUES_LISTED = 8                                # and names this many different values of a channel


class _Dataset:
    def __init__(self, f: h5py.File, key: str | None, access: str, axes: str | None, channel: object,
                 ids: object, voxel_size: bool) -> None:
        self._f = f
        if key is None:
            key = _only(f)
        if not isinstance(key, str) or not key:
            raise ValueError(f"params.key {key!r} is not the HDF5 path of a dataset; {_offers(f)}")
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
        if ids is not None and not isinstance(ids, bool):
            raise ValueError(f"params.ids {ids!r} is not true or false; true presents a float dataset of whole "
                             f"numbers as {IDS} (dataset {key!r} is {ds.dtype})")
        self._key, self._stored = key, axes
        self._channel: int | None = _channel(channel, bool(ids), ds, key, axes)
        # a channel that lies inside the rows of an unchunked dataset (stored after y or x) is every n-th number
        # of each row: the rows are read whole, as one run of bytes each, and the channel taken from them
        self._rows_hold_c: bool = (self._channel is not None and ds.chunks is None
                                   and axes.index("c") > min(axes.index("y"), axes.index("x")))
        presented = axes if self._channel is None else axes.replace("c", "")
        self.axes: str = "".join(a for a in CANONICAL if a in presented)
        self.shape: tuple[int, ...] = tuple(stored_shape[axes.index(a)] for a in self.axes)
        self._as_ids: bool = bool(ids) and ds.dtype.kind == "f"
        self.dtype: np.dtype = IDS if self._as_ids else np.dtype(ds.dtype)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(ds, axes) if voxel_size else None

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
            if a == "c" and self._channel is not None:
                if self._rows_hold_c:
                    index.append(slice(0, int(n)))
                    kept.append(a)
                    undo.append(slice(None))
                else:
                    index.append(self._channel)
                continue
            sel, backwards = _index(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])[tuple(undo)]
        if self._rows_hold_c:
            block = block.take(self._channel, axis=kept.index("c"))
            kept.remove("c")
        block = block.transpose([kept.index(a) for a in CANONICAL if a in kept])
        if self._as_ids:
            return _whole(block, self._key, self._ds.dtype)
        return np.array(block, order="C")


def _whole(block: np.ndarray, key: str, stored: np.dtype) -> np.ndarray:
    """A block of floats as int32, each value unchanged. A value that is not a whole number, or that int32 does
    not hold, is refused with the values that were met: nothing is rounded or clipped."""
    lo, hi = int(np.iinfo(IDS).min), int(np.iinfo(IDS).max)
    with np.errstate(invalid="ignore"):
        fits = np.isfinite(block) & (block == np.rint(block)) & (block >= lo) & (block <= hi)
    if not fits.all():
        bad = block[~fits]
        met = np.unique(bad[:1_000_000])     # NaN is listed once: unique puts the NaNs together
        shown = ", ".join(repr(float(v)) for v in met[:VALUES_LISTED])
        more = f" and {len(met) - VALUES_LISTED} more" if len(met) > VALUES_LISTED else ""
        finite = block[np.isfinite(block)]
        span = f"{float(finite.min())!r} to {float(finite.max())!r}" if finite.size else "no finite value"
        raise ValueError(f"dataset {key!r} ({stored}) is no mask of whole numbers: {int(bad.size)} of {block.size} "
                         f"values in the region read are not whole numbers that {IDS} holds ({lo}..{hi}): {shown}"
                         f"{more} (the region's values run from {span}). params.ids presents whole numbers stored "
                         "as floats (0.0, 1.0, 2.0, ...) as integers and rounds nothing: a dataset with other "
                         "values holds intensities or probabilities, which this snippet does not turn into a label")
    return block.astype(IDS, order="C")


def _channel(value: object, ids: bool, ds: h5py.Dataset, key: str, axes: str) -> int | None:
    """params.channel as an index of the dataset's c axis, or None for an array that keeps the axis. A label
    (params.ids) of a dataset with a c axis needs one. What does not fit is refused with what each channel
    holds."""
    stored = list(ds.shape)
    if "c" not in axes:
        if value is None:
            return None
        raise ValueError(f"params.channel {value!r} does not fit dataset {key!r}: it has no channel axis (axes "
                         f"{axes!r}, stored as {stored}). Leave channel out; or, where one of the dimensions counts "
                         "channels, say which with params.axes (one czyx letter per dimension in storage order)")
    n = int(ds.shape[axes.index("c")])
    if isinstance(value, float) and value.is_integer():     # 1.0, as a binding that went through JSON may write it
        value = int(value)
    if value is None and not ids:
        return None
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < n:
        return value
    why = (f"params.channel is needed: with params.ids the array is a label, which has no channel axis, and "
           f"dataset {key!r} has one of {n}" if value is None else
           f"params.channel {value!r} does not fit dataset {key!r}, whose channel axis has {n}")
    raise ValueError(f"{why} (axes {axes!r}, stored as {stored}; where another dimension is the one that counts "
                     f"channels, say so with params.axes). It takes one whole number 0..{n - 1}, the index along c "
                     f"of the channel that becomes the array. The file names no channel; {_channels(ds, axes)}")


def _channels(ds: h5py.Dataset, axes: str) -> str:
    """What each channel of the dataset holds, for an error to say: its different values and the share of its
    pixels that are not 0, counted on the central window of a few planes."""
    if 0 in ds.shape:
        return "the dataset is empty"
    n = int(ds.shape[axes.index("c")])
    counted = min(n, MEASURED_CHANNELS)
    window: dict[str, slice] = {}
    for a in "yx":
        size = int(ds.shape[axes.index(a)])
        start = max(0, (size - MEASURED_EDGE) // 2)
        window[a] = slice(start, min(size, start + MEASURED_EDGE))
    nz = int(ds.shape[axes.index("z")]) if "z" in axes else 1
    spread = min(nz, MEASURED_PLANES)
    planes = sorted({round(i * (nz - 1) / max(1, spread - 1)) for i in range(spread)})
    values: list[set[float]] = [set() for _ in range(counted)]
    largest = [float("-inf")] * counted
    many = [False] * counted
    nonzero = [0] * counted
    total = 0
    for z in planes:
        index = tuple(z if a == "z" else slice(0, counted) if a == "c" else window[a] for a in axes)
        block = np.asarray(ds[index])
        block = np.moveaxis(block, [a for a in axes if a != "z"].index("c"), 0)
        total += int(block[0].size)
        for c in range(counted):
            nonzero[c] += int(np.count_nonzero(block[c]))
            if not np.isnan(block[c]).all():
                largest[c] = max(largest[c], float(np.nanmax(block[c])))
            if not many[c]:
                values[c] |= {float(v) for v in np.unique(block[c])[:VALUES_LISTED + 1]}
                many[c] = len(values[c]) > VALUES_LISTED
    rows: list[str] = []
    for c in range(counted):
        ordered = sorted(values[c], key=lambda v: (v != v, v))      # NaN last
        if many[c]:
            holds = (f"more than {VALUES_LISTED} different values, {ordered[0]:g} to {largest[c]:g} (intensities "
                     "or probabilities, or ids of many objects)")
        else:
            holds = "values " + ", ".join(f"{v:g}" for v in ordered)
        rows.append(f"channel {c}: {holds}; {100 * nonzero[c] / max(1, total):.1f} % of its pixels are not 0")
    edge = f"the central {window['y'].stop - window['y'].start} x {window['x'].stop - window['x'].start} pixels"
    where = (f"planes z = {', '.join(str(z) for z in planes)} of {nz} ({edge} of each)" if "z" in axes else
             f"{edge} of the plane")
    more = f"; channels {counted}..{n - 1} were not counted" if counted < n else ""
    return f"counted on {where}: {'; '.join(rows)}{more}"


def _index(sel: int | slice, n: int) -> tuple[int | slice, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for."""
    if not isinstance(sel, slice):
        return range(n)[sel], False     # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


def _numeric(f: h5py.File) -> list[h5py.Dataset]:
    """The datasets a binding can name as `key`: every array of numbers in the file."""
    found: list[h5py.Dataset] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        # '#refs#' is where MATLAB keeps the cells its variables refer to, not variables
        if isinstance(obj, h5py.Dataset) and obj.dtype.kind in "biuf" and not name.startswith("#refs#"):
            found.append(obj)

    f.visititems(visit)
    return found


def _offers(f: h5py.File) -> str:
    """The datasets of `_numeric`, each with its dtype and stored shape, as an error names them."""
    rows = [f"{ds.name.lstrip('/')} ({ds.dtype} {list(ds.shape)})" for ds in _numeric(f)]
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _only(f: h5py.File) -> str:
    """The key of the file's one array of numbers, for a binding that names none."""
    found = _numeric(f)
    if len(found) != 1:
        raise ValueError(f"params.key is needed, the HDF5 path of the dataset to read: the file holds "
                         f"{len(found)} arrays of numbers, and only a file with exactly one is read without it; "
                         f"{_offers(f)}")
    return found[0].name.lstrip("/")


def _voxel_size(ds: h5py.Dataset, axes: str) -> dict[str, float] | None:
    """The voxel size in nm per spatial axis, from the first of these the file has:

    - `element_size_um` on the dataset (ImageJ HDF5 / ilastik convention: µm per spatial dimension);
    - `resolution` on the dataset (CREMI format: nm per dimension, as funlib/gunpowder tools write it too);
    - `element_size_um` on the file root.

    Each is in storage order, one value per spatial dimension or one per dimension. None when there is none, or
    when the one found has another length or a value that is not a positive number."""
    for attrs, name, to_nm in ((ds.attrs, "element_size_um", UM_TO_NM), (ds.attrs, "resolution", 1.0),
                               (ds.file.attrs, "element_size_um", UM_TO_NM)):
        if name not in attrs:
            continue
        try:
            vals = [float(v) for v in np.ravel(attrs[name])]
        except (TypeError, ValueError):     # text, or something else that is not numbers
            return None
        if len(vals) == len(axes):          # one per dimension: leave the channel's out
            vals = [v for a, v in zip(axes, vals) if a != "c"]
        spatial = [a for a in axes if a != "c"]
        if len(vals) == len(spatial) and all(np.isfinite(v) and v > 0 for v in vals):
            return {a: v * to_nm for a, v in zip(spatial, vals)}
        return None
    return None


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py. One it refuses (not HDF5, or cut short) is reported with its url, and its size
    when it was fetched whole."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        size = f" ({file.stat().st_size} bytes as fetched)" if isinstance(file, Path) else ""
        raise OSError(f"{url}{size} is not an HDF5 file that h5py can open: {e}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one dataset of one file, got {len(src.urls)} urls; bind each file as an "
                         "array of its own")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    return _Dataset(f, src.params.get("key"), access, src.params.get("axes"), src.params.get("channel"),
                    src.params.get("ids"), not src.params.get("ignore_voxel_size", False))
