"""One image volume of an NWB (HDF5) file, and the ROIs of a PlaneSegmentation's `voxel_mask` painted on its grid.

Written for DANDI 000714 (`sub-N_ophys.nwb`): `acquisition/NeuroPALImageRaw/data`, a MultiChannelVolume stored
(x, y, z, channel), and `processing/NeuroPAL/NeuroPALSegmentation/NeuroPALNeurons/voxel_mask`, a table of
(x, y, z, weight) rows in voxel indices of that volume, one ROI per neuron. See README.md.
"""
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nwb-volume-voxel-mask-krokicki-86"
CANONICAL = "czyx"           # the order the array's axes are reported and returned in
STORED_AXES = {"MultiChannelVolume": "xyzc"}     # storage order by the neurodata_type of the dataset's group
VOLUME_LINKS = ("imaging_volume", "imaging_plane")   # the member of an image's group that holds grid_spacing
UNIT_NM = {"meters": 1e9, "meter": 1e9, "m": 1e9, "micrometers": 1e3, "micrometer": 1e3, "microns": 1e3,
           "micron": 1e3, "um": 1e3, "nanometers": 1.0, "nanometer": 1.0, "nm": 1.0}
SKIPPED = "specifications"   # the root group of the cached NWB schemas: no data
SLAB = 64 * 2 ** 20          # bytes of whole stored rows read at a time for a plane that is cut from them
SHOWN = 12                   # entries listed in an error before it is cut
Sel = int | slice


class _Volume:
    """The image dataset with its axes in `czyx` order, or, with `voxels`, the ROI numbers on its grid without c."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, stored: str, whole: bool,
                 voxel_size_nm: dict[str, float] | None, voxels: dict[str, np.ndarray] | None, rois: int):
        self._f, self._ds, self._stored, self._voxels = f, ds, stored, voxels
        self._plane_end = max(stored.index("y"), stored.index("x")) + 1   # the stored axes after it are c or z
        size = dict(zip(stored, (int(n) for n in ds.shape)))
        self.axes = "".join(a for a in CANONICAL if a in stored and (voxels is None or a != "c"))
        self.shape = tuple(size[a] for a in self.axes)
        self.voxel_size_nm = voxel_size_nm
        if voxels is None:
            self.dtype = np.dtype(ds.dtype).newbyteorder("=")
            self.access = "file" if whole else ("chunk" if ds.chunks else "plane")
        else:       # painted from the table's rows, which are held in memory
            self.dtype = np.dtype(np.uint16 if rois < 2 ** 16 else np.uint32)
            self.access = "plane"

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        sel = {a: _index(region.get(a, slice(None)), n) for a, n in zip(self.axes, self.shape)}
        if self._voxels is None:    # the hyperslab, then its axes from storage order into czyx order
            block = _hyperslab(self._ds, [sel[a] for a in self._stored], self._plane_end)
            kept = [a for a in self._stored if isinstance(sel[a], slice)]
            return block.transpose([kept.index(a) for a in self.axes if a in kept]).astype(self.dtype, copy=False)
        spans = {a: (s.start, s.stop, s.step) if isinstance(s, slice) else (s, s + 1, 1) for a, s in sel.items()}
        out = np.zeros(tuple(len(range(*spans[a])) for a in self.axes), self.dtype)
        inside = np.ones(len(self._voxels["roi"]), bool)
        for a, (start, stop, step) in spans.items():
            at = self._voxels[a]
            inside &= (at >= start) & (at < stop) & ((at - start) % step == 0)
        hit = np.flatnonzero(inside)        # no two rows share a voxel (_voxel_rows), so the order does not matter
        out[tuple((self._voxels[a][hit] - spans[a][0]) // spans[a][2] for a in self.axes)] = self._voxels["roi"][hit]
        return out[tuple(slice(None) if isinstance(sel[a], slice) else 0 for a in self.axes)]


def _hyperslab(ds: h5py.Dataset, idx: list[Sel], plane_end: int) -> np.ndarray:
    """`ds[idx]`. Of a contiguous dataset whose c or z axes are stored after y and x (from `plane_end` on), one
    plane is every n-th value of the stored rows, which HDF5 reads value by value: 65,536 reads of two bytes for
    a 256x256 box. Those rows are read whole instead, SLAB bytes at a time, and the plane is cut from them."""
    inner = tuple(idx[plane_end:])
    if ds.chunks is not None or all(s == slice(0, n, 1) for s, n in zip(inner, ds.shape[plane_end:])):
        return np.asarray(ds[tuple(idx)])
    outer = idx[:plane_end]
    cut = (Ellipsis, *inner)
    if not isinstance(outer[0], slice):
        return np.asarray(ds[tuple(outer)])[cut]
    counts = [len(range(*s.indices(n))) if isinstance(s, slice) else 1 for s, n in zip(outer, ds.shape)]
    row = ds.dtype.itemsize * int(np.prod(counts[1:], dtype=np.int64)) * int(np.prod(ds.shape[plane_end:], dtype=np.int64))
    step = max(1, SLAB // max(row, 1)) * outer[0].step
    parts = [np.asarray(ds[(slice(at, min(at + step, outer[0].stop), outer[0].step), *outer[1:])])[cut]
             for at in range(outer[0].start, outer[0].stop, step)]
    if not parts:
        return np.asarray(ds[tuple(idx)])       # an empty selection reads nothing
    return np.concatenate(parts)


def _index(sel: Sel, n: int) -> Sel:
    """One axis selection as h5py takes it: a non-negative int, or a positive-step slice with stop >= start."""
    if isinstance(sel, slice):
        start, stop, step = sel.indices(n)
        if step < 1:
            raise ValueError(f"{NAME} reads only positive slice steps, got {sel}")
        return slice(start, max(start, stop), step)
    return range(n)[sel]        # IndexError when out of range, like numpy


def _cut(items: list[str]) -> str:
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "") or "none"


def _type(group: h5py.Group) -> str:
    kind = group.attrs.get("neurodata_type")
    return kind.decode("utf-8", "replace") if isinstance(kind, bytes) else str(kind) if kind is not None else "none"


def _is_voxel_table(ds: h5py.Dataset) -> bool:
    return ds.ndim == 1 and ds.dtype.names is not None and {"x", "y"} <= set(ds.dtype.names)


def _offers(f: h5py.File, param: str) -> str:
    """What the file offers `param`, for an error: the numeric datasets of rank 2 or more (key) or the compound
    tables with x and y fields (voxel_mask). Hard links only, and not the cached schemas under `specifications`."""
    found: list[str] = []

    def walk(group: h5py.Group, path: str) -> None:
        for name in sorted(group.keys()):
            if not isinstance(group.get(name, getlink=True), h5py.HardLink) or (not path and name == SKIPPED):
                continue
            node, where = group[name], f"{path}/{name}".lstrip("/")
            if isinstance(node, h5py.Group):
                walk(node, where)
            elif _is_voxel_table(node):
                if param == "voxel_mask":
                    found.append(f"{where} ({node.shape[0]} rows of {', '.join(node.dtype.names)})")
            elif param == "key" and node.ndim >= 2 and node.dtype.kind in "uif":
                found.append(f"{where} (shape {list(node.shape)} {node.dtype}, neurodata_type {_type(group)})")

    walk(f, "")
    what = "image datasets (numeric, rank 2 or more)" if param == "key" else "voxel mask tables (rows of x, y, ...)"
    return f"The file's {what}: {_cut(found)}"


def _dataset(f: h5py.File, path: str, param: str) -> h5py.Dataset:
    """The dataset at `path`; otherwise an error with the members of the last group reached and what the file
    offers the param."""
    node: h5py.Group | h5py.Dataset = f
    walked = ""
    for part in [p for p in path.split("/") if p]:
        if isinstance(node, h5py.Dataset) or part not in node:
            here = f"group {walked!r}" if walked else "the file's root"
            why = (f"{walked!r} is a dataset, not a group" if isinstance(node, h5py.Dataset)
                   else f"{here} has no member {part!r} (it holds: {_cut(sorted(node.keys()))})")
            raise ValueError(f"params.{param} {path!r}: {why}. {_offers(f, param)}")
        node = node[part]
        walked = f"{walked}/{part}".lstrip("/")
    if not isinstance(node, h5py.Dataset):
        raise ValueError(f"params.{param} {path!r} is a group (it holds: {_cut(sorted(node.keys()))}), not a "
                         f"dataset. {_offers(f, param)}")
    return node


def _stored_axes(ds: h5py.Dataset, key: str, axes: object) -> str:
    """The dataset's axes in storage order: params.axes, else what the neurodata_type of its group says."""
    kind = _type(ds.parent)
    what = f"dataset {key!r} has shape {list(ds.shape)} and its group is neurodata_type {kind}"
    if axes is None:
        axes = STORED_AXES.get(kind)
        if axes is None:
            raise ValueError(f"{what}, whose axis order {NAME} does not know (it knows "
                             f"{', '.join(f'{k}: {v}' for k, v in STORED_AXES.items())}); set params.axes, one of "
                             "the letters c, z, y, x per dimension in storage order, with a reason in the binding")
    if (not isinstance(axes, str) or len(axes) != ds.ndim or len(set(axes)) != len(axes)
            or not set(axes) <= set(CANONICAL) or not {"y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit: {what}; axes is one of the letters c, z, y, x per "
                         "dimension in storage order, each at most once, y and x among them (e.g. 'xyzc')")
    if ds.dtype.kind not in "uif":
        raise ValueError(f"{what} and dtype {ds.dtype}: an image is an integer or float dataset")
    return axes


def _voxel_size(group: h5py.Group, axes: str) -> dict[str, float] | None:
    """nm per spatial axis from `grid_spacing` (listed x, y, z, with a `unit` attribute) of the imaging volume the
    image's group links to; None when it is absent, lacks an axis, has an unknown unit or a value that is not > 0."""
    for name in VOLUME_LINKS:
        volume = group.get(name)
        spacing = volume.get("grid_spacing") if isinstance(volume, h5py.Group) else None
        if not isinstance(spacing, h5py.Dataset) or spacing.ndim != 1 or spacing.dtype.kind not in "uif":
            continue
        unit = spacing.attrs.get("unit")
        unit = unit.decode("utf-8", "replace") if isinstance(unit, bytes) else unit
        scale = UNIT_NM.get(unit.strip().lower()) if isinstance(unit, str) else None
        step = dict(zip("xyz", (float(v) for v in spacing[()])))
        spatial = [a for a in "zyx" if a in axes]
        if scale is None or not all(a in step and np.isfinite(step[a]) and step[a] > 0 for a in spatial):
            return None
        return {a: step[a] * scale for a in spatial}
    return None


def _voxel_rows(f: h5py.File, table: h5py.Dataset, path: str, key: str,
                size: dict[str, int]) -> tuple[dict[str, np.ndarray], int]:
    """({"z", "y", "x": index of each painted voxel, "roi": its ROI's 1-based number}, number of ROIs) from a
    `voxel_mask` column and the `<name>_index` dataset beside it, which holds the row at which each ROI's voxels
    end; without it every row is an ROI. A voxel that several ROIs list keeps the lowest number."""
    spatial = [a for a in "zyx" if a in size]
    if not _is_voxel_table(table):
        raise ValueError(f"params.voxel_mask: {path!r} has shape {list(table.shape)} and dtype {table.dtype}; a "
                         "voxel mask is a 1-D compound table with the fields x, y (and z), one row per voxel. "
                         f"{_offers(f, 'voxel_mask')}")
    kinds = {a: table.dtype[a].kind if a in table.dtype.names else None for a in spatial}
    if any(k not in ("u", "i") for k in kinds.values()):
        raise ValueError(f"params.voxel_mask: {path!r} has the fields {', '.join(table.dtype.names)}; the grid of "
                         f"{key!r} has the axes {', '.join(spatial)}, and each needs a whole-number field of its name")
    rows = table[()]
    ends = table.parent.get(f"{table.name.rpartition('/')[2]}_index")
    if isinstance(ends, h5py.Dataset):
        ends = np.asarray(ends[()], np.int64).ravel()
        if np.any(np.diff(ends, prepend=0) < 0) or (ends[-1] if ends.size else 0) != len(rows):
            raise ValueError(f"params.voxel_mask: {path}_index is not the rising row numbers at which the ROIs of "
                             f"{path!r} end, the last being its {len(rows)} rows (it has {ends.size} entries, the "
                             f"last {int(ends[-1]) if ends.size else 'none'})")
        roi = np.searchsorted(ends, np.arange(len(rows)), side="right") + 1
    else:
        ends, roi = None, np.arange(1, len(rows) + 1)
    at = {a: np.asarray(rows[a], np.int64) for a in spatial}
    outside = np.flatnonzero(np.any([(at[a] < 0) | (at[a] >= size[a]) for a in spatial], axis=0))
    if outside.size:
        k = int(outside[0])
        raise ValueError(f"params.voxel_mask: {outside.size} of the {len(rows)} voxels of {path!r} lie outside the "
                         f"grid of {key!r} ({', '.join(f'{a} {size[a]}' for a in spatial)}); the first is row {k}: "
                         f"{', '.join(f'{a}={int(at[a][k])}' for a in spatial)}. The mask is not in voxels of this image")
    # rows are in ROI order, so the first row of a voxel is that of its lowest ROI
    flat = np.ravel_multi_index(tuple(at[a] for a in spatial), tuple(size[a] for a in spatial))
    first = np.sort(np.unique(flat, return_index=True)[1])
    return {**{a: at[a][first] for a in spatial}, "roi": roi[first]}, len(rows) if ends is None else int(ends.size)


def _open(io: IO, url: str) -> tuple[h5py.File, bool]:
    try:
        fh: BinaryIO = io.open(url)
        return h5py.File(fh, "r"), False
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        return h5py.File(io.fetch(url), "r", locking=False), True


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one NWB file, got {len(src.urls)} urls")
    key, mask = src.params.get("key"), src.params.get("voxel_mask")
    for param, value in (("key", key), ("voxel_mask", mask)):
        if value is not None and (not isinstance(value, str) or not value.strip("/")):
            raise ValueError(f"params.{param} must be an HDF5 path, got {value!r}")
    f, whole = _open(io, src.urls[0])
    try:
        if key is None:
            raise ValueError(f"{NAME} needs params.key, the HDF5 path of the image dataset. {_offers(f, 'key')}")
        ds = _dataset(f, key, "key")
        stored = _stored_axes(ds, key, src.params.get("axes"))
        voxel_size_nm = _voxel_size(ds.parent, stored)
        if mask is None:
            return _Volume(f, ds, stored, whole, voxel_size_nm, None, 0)
        size = {a: int(n) for a, n in zip(stored, ds.shape) if a != "c"}
        voxels, rois = _voxel_rows(f, _dataset(f, mask, "voxel_mask"), mask, key, size)
        return _Volume(f, ds, stored, whole, voxel_size_nm, voxels, rois)
    except BaseException:
        f.close()
        raise
