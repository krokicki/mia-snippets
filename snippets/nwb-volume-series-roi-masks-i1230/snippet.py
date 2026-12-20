"""One image of an NWB (HDF5) file, a volume or a series of volumes with a t axis, and the ROIs of a
PlaneSegmentation as a label: an `image_mask` column, or a `voxel_mask` table painted on a volume's grid.

Written for DANDI 000776 (`sub-*_behavior+image+ophys.nwb`, 26 GB each, read by range):
`acquisition/CalciumImageSeries/data`, a MultiChannelVolumeSeries stored (frame, x, y, z, channel);
`acquisition/NeuroPALImageRaw/data`, a MultiChannelVolume stored (x, y, z, channel);
`processing/NeuroPAL/NeuroPALSegmentation/NeuronSegmentationROIs/image_mask`, one row that holds a volume of
instance ids stored (x, y, z); and `.../NeuroPALNeurons/voxel_mask`, rows of (x, y, z, weight). See README.md.
"""
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "nwb-volume-series-roi-masks-i1230"
CANONICAL = "tczyx"          # the order the array's axes are reported and returned in
ROI = "r"                    # the first stored axis of an image_mask, one row per ROI: no axis of the array
MASK_TYPE, MASK_NAME = "PlaneSegmentation", "image_mask"
# storage order by the neurodata_type of the dataset's group and the dataset's rank, as the schemas cached in the
# file give its dims (ndx-multichannel-volume 0.1.12; core 2.7.0 nwb.ophys for the image_mask, after its ROI axis)
STORED_AXES = {("MultiChannelVolume", 4): "xyzc", ("MultiChannelVolumeSeries", 4): "txyz",
               ("MultiChannelVolumeSeries", 5): "txyzc", (f"{MASK_TYPE} {MASK_NAME}", 4): "xyz"}
VOLUME_LINKS = ("imaging_volume", "imaging_plane")   # the member of an image's group that holds grid_spacing
UNIT_NM = {"meters": 1e9, "meter": 1e9, "m": 1e9, "micrometers": 1e3, "micrometer": 1e3, "microns": 1e3,
           "micron": 1e3, "um": 1e3, "nanometers": 1.0, "nanometer": 1.0, "nm": 1.0}
SKIPPED = "specifications"   # the root group of the cached NWB schemas: no data
SLAB = 64 * 2 ** 20          # bytes of whole stored rows read at a time for a plane that is cut from them
SHOWN = 20                   # entries listed in an error before it is cut
WALKED = 4000                # members an error's listing of the file visits before it stops
Sel = int | slice


class _Volume:
    """The dataset with its axes in `tczyx` order: an image as stored, an image_mask as ROI numbers, or, with
    `voxels`, the ROI numbers of a voxel mask table on the image's grid without c."""

    def __init__(self, f: h5py.File, ds: h5py.Dataset, stored: str, whole: bool,
                 voxel_size_nm: dict[str, float] | None, voxels: dict[str, np.ndarray] | None, rois: int):
        self._f, self._ds, self._stored, self._voxels = f, ds, stored, voxels
        self._plane_end = max(stored.index("y"), stored.index("x")) + 1   # the stored axes after it are c or z
        size = dict(zip(stored, (int(n) for n in ds.shape)))
        self._rows = size.get(ROI, 0)
        # one row of whole numbers is a volume of ids (or the mask of ROI 1): its values are the label
        self._as_stored = ROI not in stored or (self._rows == 1 and ds.dtype.kind in "ui")
        self.axes = "".join(a for a in CANONICAL if a in stored and (voxels is None or a != "c"))
        self.shape = tuple(size[a] for a in self.axes)
        self.voxel_size_nm = voxel_size_nm
        if voxels is not None:      # painted from the table's rows, which are held in memory
            self.dtype = np.dtype(np.uint16 if rois < 2 ** 16 else np.uint32)
            self.access = "plane"
            return
        self.access = "file" if whole else ("chunk" if ds.chunks else "plane")
        if self._as_stored:
            self.dtype = np.dtype(ds.dtype).newbyteorder("=")
        else:
            self.dtype = np.dtype(np.uint16 if self._rows < 2 ** 16 else np.uint32)

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Sel]) -> np.ndarray:
        sel = {a: _index(region.get(a, slice(None)), n) for a, n in zip(self.axes, self.shape)}
        if self._voxels is not None:
            return self._painted(sel)
        idx = [sel[a] for a in self._stored if a != ROI]
        if ROI not in self._stored:
            block = _hyperslab(self._ds, idx, self._plane_end)
        elif self._as_stored:
            block = _hyperslab(self._ds, [0, *idx], self._plane_end)
        else:
            block = self._roi_numbers(idx)
        kept = [a for a in self._stored if a != ROI and isinstance(sel[a], slice)]      # storage order
        return block.transpose([kept.index(a) for a in self.axes if a in kept]).astype(self.dtype, copy=False)

    def _roi_numbers(self, idx: list[Sel]) -> np.ndarray:
        """The box of an image_mask of several rows, in storage order: at each voxel the 1-based number of the
        first row whose mask is finite and not zero there, 0 where none is. Rows are read SLAB bytes at a time."""
        counts = [len(range(s.start, s.stop, s.step)) for s in idx if isinstance(s, slice)]
        out = np.zeros(counts, self.dtype)
        per_row = self._ds.dtype.itemsize * int(np.prod(counts, dtype=np.int64))
        batch = max(1, SLAB // max(per_row, 1))
        for at in range(0, self._rows, batch):
            block = _hyperslab(self._ds, [slice(at, min(at + batch, self._rows), 1), *idx], self._plane_end)
            member = block != 0
            if block.dtype.kind == "f":
                member &= np.isfinite(block)
            number = np.where(member.any(axis=0), member.argmax(axis=0) + at + 1, 0)
            out = np.where(out == 0, number, out).astype(self.dtype)
        return out

    def _painted(self, sel: dict[str, Sel]) -> np.ndarray:
        """The box of a voxel mask label: the ROI number at each voxel the table lists inside it."""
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
    a 256x256 box. Those rows are read whole instead, SLAB bytes at a time along the first axis that is a range,
    and the plane is cut from them. A chunked dataset is read as h5py reads it: the chunks under the box."""
    inner = tuple(idx[plane_end:])
    if ds.chunks is not None or all(s == slice(0, n, 1) for s, n in zip(inner, ds.shape[plane_end:])):
        return np.asarray(ds[tuple(idx)])
    outer = idx[:plane_end]
    cut = (Ellipsis, *inner)
    lead = next((k for k, s in enumerate(outer) if isinstance(s, slice)), None)
    if lead is None:
        return np.asarray(ds[tuple(outer)])[cut]
    counts = [len(range(s.start, s.stop, s.step)) if isinstance(s, slice) else 1 for s in outer]
    row = (ds.dtype.itemsize * int(np.prod(counts[lead + 1:], dtype=np.int64))
           * int(np.prod(ds.shape[plane_end:], dtype=np.int64)))
    along = outer[lead]
    step = max(1, SLAB // max(row, 1)) * along.step
    parts = [np.asarray(ds[(*outer[:lead], slice(at, min(at + step, along.stop), along.step), *outer[lead + 1:])])[cut]
             for at in range(along.start, along.stop, step)]
    if not parts:
        return np.asarray(ds[tuple(idx)])       # an empty selection reads nothing
    return np.concatenate(parts)                # the axes before `lead` are single indices: it is axis 0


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


def _kind(ds: h5py.Dataset) -> str:
    """What decides a dataset's axes: the neurodata_type of its group, and for a PlaneSegmentation's image_mask
    column that it is one."""
    kind, name = _type(ds.parent), ds.name.rpartition("/")[2]
    return f"{kind} {name}" if kind == MASK_TYPE and name == MASK_NAME else kind


def _is_voxel_table(ds: h5py.Dataset) -> bool:
    return ds.ndim == 1 and ds.dtype.names is not None and {"x", "y"} <= set(ds.dtype.names)


def _offers(f: h5py.File, param: str) -> str:
    """What the file offers `param`, for an error: the numeric datasets of rank 2 or more (key) or the compound
    tables with x and y fields (voxel_mask). Hard links only, not the cached schemas under `specifications`, and
    at most WALKED members: only an error walks the file, and it says where it stopped."""
    found: list[str] = []
    left = [WALKED]

    def walk(group: h5py.Group, path: str) -> None:
        for name in sorted(group.keys()):
            if left[0] <= 0:
                return
            if not isinstance(group.get(name, getlink=True), h5py.HardLink) or (not path and name == SKIPPED):
                continue
            left[0] -= 1
            node, where = group[name], f"{path}/{name}".lstrip("/")
            if isinstance(node, h5py.Group):
                walk(node, where)
            elif _is_voxel_table(node):
                if param == "voxel_mask":
                    found.append(f"{where} ({node.shape[0]} rows of {', '.join(node.dtype.names)})")
            elif param == "key" and node.ndim >= 2 and node.dtype.kind in "uifb":
                found.append(f"{where} (shape {list(node.shape)} {node.dtype}, neurodata_type {_kind(node)})")

    walk(f, "")
    what = "image datasets (numeric, rank 2 or more)" if param == "key" else "voxel mask tables (rows of x, y, ...)"
    stopped = "" if left[0] > 0 else f" (the listing stopped after {WALKED} members of the file)"
    return f"The file's {what}: {_cut(found)}{stopped}"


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
    """The dataset's axes in storage order, the ROI axis of an image_mask as ROI: params.axes, else what the
    neurodata_type of its group and its rank say."""
    kind = _kind(ds)
    mask = kind.endswith(f" {MASK_NAME}")
    what = f"dataset {key!r} has shape {list(ds.shape)} and its group is neurodata_type {kind.split()[0]}"
    letters, rank = ("zyx", ds.ndim - 1) if mask else (CANONICAL, ds.ndim)
    which = (f"an {MASK_NAME} column, whose first dimension is its ROIs: axes is one of the letters z, y, x for "
             "each dimension after it" if mask else "axes is one of the letters t, c, z, y, x per dimension")
    if axes is None:
        axes = STORED_AXES.get((kind, ds.ndim))
        if axes is None:
            known = ", ".join(f"{k} of rank {n}: {v}" for (k, n), v in STORED_AXES.items())
            raise ValueError(f"{what}, whose axis order {NAME} does not know (it knows {known}); set params.axes "
                             f"({which}, in storage order), with a reason in the binding")
    if (not isinstance(axes, str) or len(axes) != rank or len(set(axes)) != len(axes)
            or not set(axes) <= set(letters) or not {"y", "x"} <= set(axes)):
        raise ValueError(f"params.axes {axes!r} does not fit: {what}; {which}, in storage order, each at most "
                         f"once, y and x among them (e.g. {'xyz' if mask else 'txyzc'!r})")
    if ds.dtype.kind not in ("uifb" if mask else "uif"):
        raise ValueError(f"{what} and dtype {ds.dtype}: an image is an integer or float dataset")
    return ROI + axes if mask else axes


def _frames_in_order(ds: h5py.Dataset, key: str) -> None:
    """Frame i of a series is index i of its t axis: an NWB TimeSeries is stored in time order, frame i at
    `starting_time` + i / rate or at `timestamps[i]`. Where the group has `timestamps`, they must not fall."""
    stamps = ds.parent.get("timestamps")
    if not isinstance(stamps, h5py.Dataset) or stamps.ndim != 1 or stamps.dtype.kind not in "uif":
        return
    back = np.flatnonzero(np.diff(np.asarray(stamps[()], np.float64)) < 0)
    if back.size:
        k = int(back[0]) + 1
        raise ValueError(f"dataset {key!r}: the series' timestamps fall at {back.size} of its {stamps.shape[0]} "
                         f"frames, first at frame {k} ({float(stamps[k - 1])!r} then {float(stamps[k])!r}), so "
                         f"its frames are not stored in the order they were taken; {NAME} does not reorder them")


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
    end; without it every row is an ROI. A row whose `weight` is zero or not finite is no voxel of its ROI. A
    voxel that several ROIs list keeps the lowest number."""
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
    rois = len(rows) if ends is None else int(ends.size)
    if "weight" in table.dtype.names and table.dtype["weight"].kind in "uif":
        weight = np.asarray(rows["weight"], np.float64)
        member = np.flatnonzero(np.isfinite(weight) & (weight != 0))
        rows, roi = rows[member], roi[member]
    at = {a: np.asarray(rows[a], np.int64) for a in spatial}
    outside = np.flatnonzero(np.any([(at[a] < 0) | (at[a] >= size[a]) for a in spatial], axis=0))
    if outside.size:
        k = int(outside[0])
        raise ValueError(f"params.voxel_mask: {outside.size} of the {len(rows)} voxels of {path!r} lie outside the "
                         f"grid of {key!r} ({', '.join(f'{a} {size[a]}' for a in spatial)}); the first is ROI "
                         f"{int(roi[k])}: {', '.join(f'{a}={int(at[a][k])}' for a in spatial)}. The mask is not in "
                         "voxels of this image")
    # rows are in ROI order, so the first row of a voxel is that of its lowest ROI
    flat = np.ravel_multi_index(tuple(at[a] for a in spatial), tuple(size[a] for a in spatial))
    first = np.sort(np.unique(flat, return_index=True)[1])
    return {**{a: at[a][first] for a in spatial}, "roi": roi[first]}, rois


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
        if "t" in stored:
            _frames_in_order(ds, key)
        voxel_size_nm = _voxel_size(ds.parent, stored)
        if mask is None:
            return _Volume(f, ds, stored, whole, voxel_size_nm, None, 0)
        if ROI in stored:
            raise ValueError(f"params.key {key!r} is an {MASK_NAME} column, a label by itself; params.voxel_mask "
                             "is painted on the grid of an image, so give the label the key of the raw it pairs with")
        if "t" in stored:
            raise ValueError(f"params.key {key!r} is a series of {ds.shape[stored.index('t')]} frames, and a "
                             f"voxel mask table has no frame axis: nothing in an NWB file says that the voxels of "
                             f"{mask!r} are those of every frame, so {NAME} paints it only on the grid of a volume "
                             "without t (README: the tables of DANDI 000776)")
        size = {a: int(n) for a, n in zip(stored, ds.shape) if a != "c"}
        voxels, rois = _voxel_rows(f, _dataset(f, mask, "voxel_mask"), mask, key, size)
        return _Volume(f, ds, stored, whole, voxel_size_nm, voxels, rois)
    except BaseException:
        f.close()
        raise
