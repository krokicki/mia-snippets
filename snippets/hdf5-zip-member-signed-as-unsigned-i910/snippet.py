"""One HDF5 dataset from a zip member or a plain URL, read with h5py and handed on in czyx order; `unsigned`
presents a dataset declared as a signed integer type as the unsigned type of the same width.

Supersedes hdf5-zip-member-krokicki-134 and reads every file as it does: io.open with h5py's file-object driver
(io.fetch for a deflated member or a server without Range), the array presented in czyx order whatever order the
file stores, MATLAB variables in MATLAB's reversed order, `planes` for a run of z planes, `flip` for an axis that
runs against the paired raw's, `background` for a label whose "no object" is not stored as 0, the voxel size from
`element_size_um` or `resolution`, `key` left out for a file with one array of numbers.

What it adds is for a dataset whose samples are unsigned but whose HDF5 type says signed. The 28 tomograms of
zenodo-14232607 (inner ear ribbon synapses) all declare `raw` as int8. In 21 of them the bytes are grey values
0..255: read as unsigned, the histogram is one peak with thin tails that cross 127|128 unbroken and pile up at 0
and 255, where values were clipped; read as int8 the tails break off at -128 and go on at 127, so that the
darkest voxels (gold beads) come out as the brightest, and in the four files whose peak lies near 128 the plain
background is torn into black and white speckle. The other 7 files are signed as declared. MRC mode 0, which
these volumes were converted from, is the likely source: the MRC2014 format calls it signed, IMOD wrote unsigned
bytes in it, and a conversion that goes by the mode alone gets int8 for both.

- `unsigned: true` presents a signed integer dataset (int8, int16, int32, int64) as uint8, uint16, uint32,
  uint64: the bytes that are stored, under the other type, so -128 reads 128 and -1 reads 255. Nothing is scaled
  or clipped. It is the binding's claim, made for each file on its own: the file states the signed type and
  nothing else, and opening an array must not read the voxels that would show it.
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
                 background: object, voxel_size: bool, planes: object, unsigned: object) -> None:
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
        if not isinstance(flip, str) or len(set(flip)) != len(flip) or not set(flip) <= set(axes):
            raise ValueError(f"params.flip {flip!r} does not fit dataset {key!r}: it takes letters of the dataset's "
                             f"axes, each once; the axes are {axes!r} (stored as {list(stored_shape)})")
        self._key, self._stored, self._flip = key, axes, flip
        self.axes: str = "".join(a for a in CANONICAL if a in axes)
        # per stored dimension, the indexes the array presents, as the dataset numbers them (after `flip`)
        self._window: list[range] = [range(n) for n in stored_shape]
        if planes is not None:
            kept = _planes(planes, key, axes, stored_shape)
            self._window[axes.index("z")] = kept
        self.shape: tuple[int, ...] = tuple(len(self._window[axes.index(a)]) for a in self.axes)
        self.dtype: np.dtype = _presented(np.dtype(ds.dtype), unsigned, key, f)
        self._background: list[np.generic] = _background(background, self.dtype, key)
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
        for a, n, window in zip(self._stored, self._ds.shape, self._window):
            sel, backwards = _index(region.get(a, slice(None)), window, int(n), a in self._flip)
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])
        if block.dtype != self.dtype:   # `unsigned`: the bytes as read, under the unsigned type of their width
            block = block.view(self.dtype)
        if self._background:
            block = self._zeroed(block)
        return np.array(block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept]), order="C")

    def _zeroed(self, block: np.ndarray) -> np.ndarray:
        """The block with every stored background value as 0. A stored 0 that is not named as background would
        become background by this, so it is refused."""
        if not any(v == 0 for v in self._background) and not block.all():
            named = ", ".join(str(v) for v in self._background)
            raise ValueError(f"dataset {self._key!r} stores 0 as well as the background {named} in the region read "
                             f"({int(block.size - np.count_nonzero(block))} of {block.size} values): returning the "
                             "background as 0 would merge the two. If 0 means no object too, name both: "
                             f"params.background [{named}, 0]; if 0 is an object's id this snippet cannot keep it "
                             "apart from the background")
        for v in self._background:      # in place: the block is h5py's fresh copy of the region
            if v != 0:
                block[block == v] = 0
        return block


def _presented(stored: np.dtype, unsigned: object, key: str, f: h5py.File) -> np.dtype:
    """The dtype the array has: the dataset's own, or with params.unsigned true the unsigned integer type of the
    same width and byte order, which a signed integer dataset's bytes are then read as. Anything but true or
    false, and true for a dataset that is not a signed integer, is refused with what the file holds."""
    if unsigned is None or unsigned is False:
        return stored
    if unsigned is not True:
        raise ValueError(f"params.unsigned {unsigned!r} is not true or false; true presents a signed integer "
                         f"dataset as the unsigned type of its width (dataset {key!r} is {stored})")
    if stored.kind != "i":
        raise ValueError(f"params.unsigned true does not fit dataset {key!r} of dtype {stored}: it presents a "
                         "signed integer dataset (int8, int16, int32, int64) as the unsigned type of the same "
                         f"width, and this one is {'unsigned already' if stored.kind in 'ub' else 'not an integer'}"
                         f"; leave it out here. {_offers(f)}")
    return np.dtype(f"{stored.byteorder}u{stored.itemsize}")


def _background(value: object, dtype: np.dtype, key: str) -> list[np.generic]:
    """params.background as values of the array's dtype (the unsigned one under params.unsigned): one number or
    a list of them, `max` standing for the largest value of an integer dtype. A value the dtype cannot hold is
    refused with the dtype's range."""
    if value is None:
        return []
    if dtype.kind == "f":
        lo, hi, takes = None, None, f"numbers ({dtype} is a float type; 'max' is for integer types)"
    else:
        lo, hi = (0, 1) if dtype.kind == "b" else (int(np.iinfo(dtype).min), int(np.iinfo(dtype).max))
        takes = f"whole numbers {lo}..{hi}, or 'max' for {hi}"
    out: list[np.generic] = []
    for v in value if isinstance(value, (list, tuple)) else [value]:
        if isinstance(v, str) and v.strip().lower() == "max" and hi is not None:
            v = hi
        elif isinstance(v, str):
            try:
                v = int(v.strip(), 0)
            except ValueError:
                v = None
        elif isinstance(v, float) and v.is_integer():   # 255.0, as a binding that went through JSON may write it
            v = int(v)
        whole = isinstance(v, int) and not isinstance(v, bool)
        if hi is not None:
            fits = whole and lo <= v <= hi
        else:
            fits = whole or (isinstance(v, float) and bool(np.isfinite(v)))
        if fits:
            try:
                out.append(dtype.type(v))
            except OverflowError:       # a whole number beyond what a float dtype holds
                fits = False
        if not fits:
            raise ValueError(f"params.background {value!r} does not fit dataset {key!r} of dtype {dtype}: it takes "
                             f"{takes}, one value or a list of them, each a value the dataset stores for 'no "
                             "object'")
    return out


def _planes(value: object, key: str, axes: str, stored_shape: tuple[int, ...]) -> range:
    """params.planes as the z indexes the array presents: [start, stop], stop not included, counted from 0 in the
    dataset's z as it is presented (after `flip`). Anything else is refused with the number of planes there are."""
    if "z" not in axes:
        raise ValueError(f"params.planes {value!r} does not fit dataset {key!r}: it keeps a run of z planes, and the "
                         f"dataset has no z (axes {axes!r}, stored as {list(stored_shape)})")
    n = stored_shape[axes.index("z")]
    pair = list(value) if isinstance(value, (list, tuple)) else []
    pair = [int(v) if isinstance(v, float) and v.is_integer() else v for v in pair]   # 888.0, through JSON
    if (len(pair) != 2 or not all(isinstance(v, int) and not isinstance(v, bool) for v in pair)
            or not 0 <= pair[0] < pair[1] <= n):
        raise ValueError(f"params.planes {value!r} does not fit dataset {key!r}, which has {n} z planes (axes "
                         f"{axes!r}, stored as {list(stored_shape)}): it takes [start, stop] with 0 <= start < stop "
                         f"<= {n}, the array being planes start..stop-1; [0, {n}] is the whole dataset")
    return range(pair[0], pair[1])


def _index(sel: int | slice, window: range, n: int, flipped: bool) -> tuple[int | slice, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    the rows it reads come out in the opposite order to the one asked for. `window`: the indexes of this axis
    that the array presents (all n of them, or the run `planes` keeps), which `sel` counts in. `flipped`: index
    i is stored at n - 1 - i."""
    if not isinstance(sel, slice):
        i = window[sel]             # IndexError when out of range, like numpy
        return (n - 1 - i if flipped else i), False
    r = window[sel]
    if flipped:
        r = range(n - 1 - r.start, n - 1 - r.stop, -r.step)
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
        raise OSError(f"{url}{size} is not an HDF5 file that h5py can open: {e}. A file that is cut short "
                      "('truncated file': it ends before the end its own superblock states) or that is not "
                      "HDF5 holds no array this snippet can read; bind the dataset's other files without it") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"hdf5-zip-member-signed-as-unsigned-i910 reads one file, got {len(src.urls)} urls; "
                         "several files that make up one volume along z are bound as one array each, and a label "
                         "that spans them once per file, with params.planes naming the planes that file holds")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    return _Dataset(f, src.params.get("key"), access, src.params.get("axes"), src.params.get("flip", ""),
                    src.params.get("background"), not src.params.get("ignore_voxel_size", False),
                    src.params.get("planes"), src.params.get("unsigned"))
