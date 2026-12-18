"""One sample of an HDF5 dataset that stacks independent volumes (or images) along a sample axis.

A training set is often written as one dataset per kind of array, every sample stacked along the first stored
dimension: `lr_cube`, stored [4490, 5, 256, 256], and `hr_denoise_cube`, stored [4490, 20, 256, 256], in
data_d4.h5 of Zenodo 19929571 are 4490 cubes each, cut from many places of a specimen. The sample axis is none of
c, z, y, x: the cubes are not channels of one volume and not one long z. So an array of this snippet is ONE
sample, `index` along the sample axis, presented as the zyx volume (yx image, czyx volume) it is, and a binding
holds one entry per sample it wants.

The file is opened by range with h5py's file-object driver and never walked: `key` is followed one path
component at a time, and a key that is missing or wrong is answered with the member names of the one group
reached (link names; only the first few members are opened, for their dtype and stored shape). See README.md.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-sample-axis-i847"
SAMPLE = "n"                                        # the letter of the sample axis in params.axes
CANONICAL = "czyx"                                  # the order every array is presented in
DEFAULT_AXES = {3: "nyx", 4: "nzyx", 5: "nczyx"}    # storage order by rank, unless params.axes says otherwise
DESCRIBED = 12                  # members of a group opened for an error (dtype and stored shape); the rest by name
NAMED = 40                      # member names in an error before it is cut
UM_TO_NM = 1e3


class _Sample:
    """Sample `index` of dataset `ds`: the dataset without its sample axis, in czyx order."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, stored: str, index: int, access: str) -> None:
        self._f, self._ds, self._stored, self._index = f, ds, stored, index
        sizes = dict(zip(stored, (int(n) for n in ds.shape)))
        self.axes: str = "".join(a for a in CANONICAL if a in stored)
        self.shape: tuple[int, ...] = tuple(sizes[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype(ds.dtype).newbyteorder("=")
        self.voxel_size_nm: dict[str, float] | None = _voxel_size(ds, stored)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        unknown = sorted(set(region) - set(self.axes))
        if unknown:
            raise KeyError(f"region names {unknown}, and the array's axes are {self.axes!r}")
        index: list[int | slice] = []
        kept: list[str] = []            # the axes the block keeps, in storage order
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self._stored, self._ds.shape):
            if a == SAMPLE:
                index.append(self._index)
                continue
            sel, backwards = _selection(region.get(a, slice(None)), int(n))
            index.append(sel)
            if isinstance(sel, slice):
                kept.append(a)
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])      # h5py reads the hyperslab: only the chunks (rows) under it
        block = block[tuple(undo)].transpose([kept.index(a) for a in CANONICAL if a in kept])
        return np.array(block, dtype=self.dtype, order="C")


def _selection(sel: int | slice, n: int) -> tuple[int | slice, bool]:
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


def _whole(value: object) -> int | None:
    """A param that is a whole number, as an int (3.0 is one, through JSON; true is not); None otherwise."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _what(node: h5py.Group | h5py.Dataset | None) -> str:
    if isinstance(node, h5py.Dataset):
        return f"{node.dtype} {[int(n) for n in node.shape]}"
    return "a group" if isinstance(node, h5py.Group) else "not a dataset or a group"


def _offers(group: h5py.Group, walked: str) -> str:
    """What a group holds, for an error: its members' names (link names, no member's header read), and for the
    first DESCRIBED of them what each is, a group or a dataset with its dtype and stored shape. Nothing below
    the group is visited, so a file of many objects costs what this one group costs."""
    names = sorted(group.keys())
    where = f"group {walked!r}" if walked else "the file's root"
    if not names:
        return f"{where} holds nothing"
    rows = [f"{name} ({_what(group.get(name))})" for name in names[:DESCRIBED]]
    rows += names[DESCRIBED:NAMED]
    more = f", ... ({len(names)} in all, the last {names[-1]})" if len(names) > NAMED else ""
    described = "" if len(names) <= DESCRIBED else f"; the first {DESCRIBED} with what they are"
    return (f"{where} holds {len(names)} member{'s' if len(names) != 1 else ''} (a dataset with its dtype and "
            f"stored shape{described}): {', '.join(rows)}{more}")


def _dataset(f: h5py.File, key: object) -> tuple[h5py.Dataset, str]:
    """The dataset at `key` and its path, reached one path component at a time. A key that is missing, names
    no member or ends at a group is refused with what the last group reached holds."""
    if not isinstance(key, str) or not key.strip("/"):
        raise ValueError(f"params.key is needed, the HDF5 path of the dataset to read (got {key!r}); {_offers(f, '')}"
                         ". A group's members are listed by naming the group as key")
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in key.split("/") if p]:
        if not isinstance(node, h5py.Group):
            raise ValueError(f"params.key {key!r}: {walked!r} is a dataset ({_what(node)}), not a group; it is "
                             "the key to name")
        if part not in node:
            raise ValueError(f"params.key {key!r}: there is no member {part!r}; {_offers(node, walked)}")
        node = node.get(part)
        walked = f"{walked}/{part}".lstrip("/")
    if isinstance(node, h5py.Group):
        raise ValueError(f"params.key {key!r} is a group, not a dataset; {_offers(node, walked)}. Name one of its "
                         f"datasets, as {walked}/<member>")
    if not isinstance(node, h5py.Dataset):
        raise ValueError(f"params.key {key!r} is not a dataset (a committed datatype or a link that leads nowhere)")
    if node.dtype.kind not in "biuf":
        raise ValueError(f"params.key {key!r} is {node.dtype} {[int(n) for n in node.shape]} (text, references or "
                         "a compound), not an array of numbers")
    return node, walked


def _stored_axes(ds: h5py.Dataset, key: str, axes: object) -> str:
    """The axis letter of every stored dimension: `n` for the sample axis and letters of czyx for the rest."""
    shape = [int(n) for n in ds.shape]
    takes = (f"one letter per stored dimension, in storage order: {SAMPLE} for the sample axis (the dimension "
             f"that counts independent volumes) and different letters of {CANONICAL!r}, y and x among them, for "
             "the others")
    if axes is None:
        axes = DEFAULT_AXES.get(ds.ndim)
        if axes is None:
            raise ValueError(f"dataset {key!r} is stored as {shape}, rank {ds.ndim}: without params.axes a dataset "
                             f"of rank 3, 4 or 5 is read, as {', '.join(DEFAULT_AXES.values())}. A dataset of "
                             f"another rank needs params.axes, {takes}; one without a sample axis is not for this "
                             "snippet")
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(SAMPLE + CANONICAL) or not {SAMPLE, "y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit dataset {key!r}, stored as {shape}: it takes {takes}; "
                         f"{ds.ndim} letters here, e.g. {DEFAULT_AXES.get(ds.ndim, 'nzyx')!r}")
    return axes


def _sample(ds: h5py.Dataset, key: str, stored: str, index: object) -> int:
    """params.index as the position along the sample axis; refused with the stored shape when it is missing or
    outside the dataset."""
    shape = [int(n) for n in ds.shape]
    at = stored.index(SAMPLE)
    count = shape[at]
    rest = "".join(a for a in CANONICAL if a in stored)
    each = [shape[stored.index(a)] for a in rest]
    layout = f"in chunks of {[int(n) for n in ds.chunks]}" if ds.chunks else "unchunked"
    holds = (f"dataset {key!r} is stored as {shape} (axes {stored!r}, {ds.dtype}, {layout}): {count} samples along "
             f"stored dimension {at}, each {rest} {each}")
    i = _whole(index)
    if i is None:
        raise ValueError(f"params.index is needed, the one sample this array is (got {index!r}); {holds}. index "
                         f"takes a whole number 0..{count - 1}; bind the dataset once per sample wanted")
    if not 0 <= i < count:
        raise IndexError(f"params.index {i} is outside the dataset; {holds}. index takes a whole number "
                         f"0..{count - 1}")
    return i


def _voxel_size(ds: h5py.Dataset, stored: str) -> dict[str, float] | None:
    """The voxel size in nm per spatial axis, from the first of these the file has: `element_size_um` on the
    dataset (the ImageJ HDF5 / ilastik convention, micrometres), `resolution` on the dataset (CREMI, nm),
    `element_size_um` on the file's root. Each is in storage order, one value per spatial dimension or one per
    stored dimension. None when there is none, or when the one found has another length or a value that is not
    a positive number."""
    spatial = [a for a in stored if a in "zyx"]
    for attrs, name, to_nm in ((ds.attrs, "element_size_um", UM_TO_NM), (ds.attrs, "resolution", 1.0),
                               (ds.file.attrs, "element_size_um", UM_TO_NM)):
        if name not in attrs:
            continue
        try:
            vals = [float(v) for v in np.ravel(attrs[name])]
        except (TypeError, ValueError):     # text, or something else that is not numbers
            return None
        if len(vals) == len(stored) and len(stored) != len(spatial):    # one per dimension: keep the spatial ones
            vals = [v for a, v in zip(stored, vals) if a in "zyx"]
        if len(vals) == len(spatial) and all(np.isfinite(v) and v > 0 for v in vals):
            return {a: v * to_nm for a, v in zip(spatial, vals)}
        return None
    return None


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses (not HDF5, or cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one HDF5 file, got {len(src.urls)} urls; each sample of each dataset is "
                         "its own array (params.key, params.index)")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    try:
        ds, key = _dataset(f, src.params.get("key"))
        stored = _stored_axes(ds, key, src.params.get("axes"))
        index = _sample(ds, key, stored, src.params.get("index"))
        return _Sample(f, ds, stored, index, access)
    except Exception:
        f.close()
        raise
