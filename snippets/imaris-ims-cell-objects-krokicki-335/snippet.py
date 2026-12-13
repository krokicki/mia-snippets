"""The cells of one Imaris Cells object of an .ims file (the HDF5 "Imaris 5.5" format) as a zyx instance label on the
grid of the file's image, from a zip member or a plain URL.

An Imaris Cells object is not a channel of DataSet/. It is spread over three places of the file:

- Scene8/Content/Cells<K>: the object (attributes Name and ImageMasksId) and Cells/Cell, a table with one row per
  cell: ID (the number Imaris shows), IDMaskImage (the ImageMasksId again), IDMaskImageIndex (the cell's label in the
  mask image) and IDMaskImageTime;
- Scene8/Content/ImageMasks<J> with the same ImageMasksId: the table Label of (Label, Color) rows. A voxel of the mask
  image does not hold a label: it holds a "color", a number that stands for the set of labels the voxel is in (regions
  overlap: label 1 of the test file is the whole volume, and every cell lies inside it);
- DataSet<N>, a uint32 image whose DataSetInfo<N>/Channel 0 has the ImageMasksId as its Name. Imaris writes a new copy
  of every mask image with each save and keeps the old ones, so the same Name occurs many times; the copy with the
  highest N is the one the scene's tables describe.

A voxel's value here is 1 + the ID of the cell it is in (Imaris numbers cells from 0), and 0 outside every cell of
the object. A voxel in several cells of the object gets the highest ID.

The mask image is read index for index: its voxel (z, y, x) is the image's voxel (z, y, x). `shape` is the image's
size (ImageSizeZ/Y/X of DataSet/, which Imaris pads the stored arrays beyond), and what a mask image holds past it is
never read.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imaris-ims-cell-objects-krokicki-335"
AXES = "zyx"                                    # the order Imaris stores Data in
DATASET, INFO, CONTENT = "DataSet", "DataSetInfo", "Scene8/Content"
LEVEL, TIME, CHANNEL = "ResolutionLevel", "TimePoint", "Channel"
SIZE = ("ImageSizeZ", "ImageSizeY", "ImageSizeX")
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
LISTED = 40                                     # objects named in an error
VALUES = 30                                     # label values named per object
TEXT = 60                                       # characters kept of a name the file states
COLORS = 1 << 24                                # the longest color table held (uint32 each)


def _text(attrs: h5py.AttributeManager, name: str) -> str | None:
    """An Imaris attribute as text: the characters of its array joined (a scalar string or a number, as other
    writers store them, is read too). None when the attribute is missing or cannot be read as text."""
    if name not in attrs:
        return None
    try:
        value = np.asarray(attrs[name])
    except (TypeError, ValueError, OSError):
        return None
    parts: list[str] = []
    for v in value.ravel().tolist():
        parts.append(v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v))
    return "".join(parts).replace("\x00", "").strip()


def _number(attrs: h5py.AttributeManager, name: str) -> float | None:
    text = _text(attrs, name)
    try:
        value = float(text) if text else None
    except ValueError:
        return None
    return value if value is not None and np.isfinite(value) else None


def _shown(text: object) -> str:
    """Text the file states, as an error shows it: one line, cut."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    clean = "".join(ch if ch.isprintable() else " " for ch in str(text or "").replace("\x00", "")).strip()
    return repr(clean[:TEXT] + ("..." if len(clean) > TEXT else ""))


def _numbered(group: h5py.Group, prefix: str, sep: str = "") -> list[int]:
    """The numbers n of the subgroups named '<prefix><sep><n>', ascending."""
    found: list[int] = []
    for name in group:
        tail = name[len(prefix) + len(sep):]
        if name.startswith(prefix + sep) and tail.isdecimal() and isinstance(group.get(name), h5py.Group):
            found.append(int(tail))
    return sorted(found)


def _folders(group: h5py.Group, prefix: str) -> list[int]:
    """The numbers n of the members named '<prefix><n>', ascending, by name alone: none of them is opened."""
    return sorted(int(name[len(prefix):]) for name in group
                  if name.startswith(prefix) and name[len(prefix):].isdecimal())


def _image_size(attrs: h5py.AttributeManager, names: tuple[str, str, str]) -> tuple[int, int, int] | None:
    """An image size (z, y, x) from three attributes; None unless all three are whole numbers above 0."""
    size: list[int] = []
    for name in names:
        v = _number(attrs, name)
        if v is None or v < 1 or v != int(v):
            return None
        size.append(int(v))
    return size[0], size[1], size[2]


def _table(group: h5py.Group, name: str, fields: tuple[str, ...]) -> np.ndarray | None:
    """A table of the scene (a 1D compound dataset) with at least `fields`; None when the file has no such table."""
    ds = group.get(name)
    if not isinstance(ds, h5py.Dataset) or ds.ndim != 1 or ds.dtype.names is None \
            or any(n not in ds.dtype.names for n in fields):
        return None
    return np.asarray(ds[()])


def _holds(group: h5py.Group) -> str:
    names = sorted(group)
    return ", ".join(_shown(n) for n in names[:LISTED]) + (f" and {len(names) - LISTED} more" if len(names) > LISTED
                                                           else "") or "nothing"


class _Object:
    """One Cells<K> folder of the scene: what its tables say, read when the object is opened or listed."""

    def __init__(self, content: h5py.Group, k: int) -> None:
        self.k, self.folder = k, f"Cells{k}"
        self.where = f"{CONTENT}/{self.folder}"
        group = content.get(self.folder)
        if not isinstance(group, h5py.Group):
            raise ValueError(f"{self.where} is not a folder")
        self.group: h5py.Group = group
        self.name = _text(group.attrs, "Name") or ""
        cells = group.get("Cells")
        table = _table(cells, "Cell", ("ID", "IDMaskImage", "IDMaskImageIndex")) \
            if isinstance(cells, h5py.Group) else None
        if table is None:
            raise ValueError(f"{self.where} has no table Cells/Cell with ID, IDMaskImage and IDMaskImageIndex; it "
                             f"holds {_holds(group)}")
        self.ids = table["ID"].astype(np.int64)
        self.labels = table["IDMaskImageIndex"].astype(np.int64)
        self.mask_ids = sorted({int(v) for v in table["IDMaskImage"].tolist()})
        self.times = sorted({int(v) for v in table["IDMaskImageTime"].tolist()}) \
            if "IDMaskImageTime" in table.dtype.names else [0]
        nuclei = group.get("Nuclei")
        nucleus = nuclei.get("Nucleus") if isinstance(nuclei, h5py.Group) else None
        self.nuclei = int(nucleus.shape[0]) if isinstance(nucleus, h5py.Dataset) and nucleus.ndim == 1 else 0

    def label_values(self) -> str:
        """The label values Imaris holds for the object's cells, per label group, each with the number of cells that
        carry it: LabelSets gives runs of LabelSetLabelIDs (rows of LabelValues) and of LabelSetObjectIDs (cell IDs)."""
        g = self.group
        values, groups = _table(g, "LabelValues", ("LabelValue",)), _table(g, "LabelGroupNames", ("EndLabelValue",))
        sets = _table(g, "LabelSets", ("EndLabelIDs", "EndObjectIDs"))
        of_label, of_object = _table(g, "LabelSetLabelIDs", ("IDLabel",)), _table(g, "LabelSetObjectIDs", ("IDObject",))
        if values is None or len(values) == 0:
            return "no label values"
        counts = [0] * len(values)
        if sets is not None and of_label is not None and of_object is not None:
            cells, a, b = set(self.ids.tolist()), 0, 0
            for end_a, end_b in sets.tolist():
                n = sum(1 for o in of_object["IDObject"][b:end_b].tolist() if o in cells)
                for v in of_label["IDLabel"][a:end_a].tolist():
                    if 0 <= v < len(counts):
                        counts[v] += n
                a, b = end_a, end_b
        rows, start = [], 0
        names = [(str(_shown(n)), int(e)) for n, e in groups[["LabelGroupName", "EndLabelValue"]].tolist()] \
            if groups is not None and "LabelGroupName" in groups.dtype.names else []
        for group_name, end in names or [("''", len(values))]:
            part = [f"{_shown(values['LabelValue'][i])} on {counts[i]}" for i in range(start, min(end, len(values)))
                    if counts[i]]           # a value no cell of the object carries is left out
            more = f" and {len(part) - VALUES} more" if len(part) > VALUES else ""
            if part:
                rows.append(f"group {group_name}: {', '.join(part[:VALUES])}{more}")
            start = end
        return "label values (on how many cells) " + "; ".join(rows) if rows else "no label values on its cells"


class _Cells:
    def __init__(self, f: h5py.File, wanted: object, access: str, voxel_size: bool) -> None:
        self._f = f
        self._size = self._image_size_of_file()
        content = f.get(CONTENT)
        numbers = _folders(content, "Cells") if isinstance(content, h5py.Group) else []
        if not numbers:
            raise ValueError(f"the file has no Imaris Cells object (no {CONTENT}/Cells<K> folder; "
                             + (f"{CONTENT} holds {_holds(content)}" if isinstance(content, h5py.Group)
                                else f"its top level has no {CONTENT}") + ")")
        self._content: h5py.Group = content
        obj = self._choose(wanted, numbers)
        if len(obj.ids) == 0:
            raise ValueError(f"{obj.where} ({_shown(obj.name)}) has no cells; {self._offers(numbers)}")
        if len(obj.mask_ids) != 1 or len(obj.times) != 1:
            raise ValueError(f"the cells of {obj.where} ({_shown(obj.name)}) are in mask images {obj.mask_ids} at time "
                             f"points {obj.times}; {NAME} reads an object whose cells share one mask image and one "
                             "time point")
        if int(obj.ids.min()) < 0 or int(obj.ids.max()) >= np.iinfo(np.uint32).max:
            raise ValueError(f"{obj.where}: cell IDs {int(obj.ids.min())}..{int(obj.ids.max())} do not fit 1 + ID in "
                             "uint32")
        mask_id, time = obj.mask_ids[0], obj.times[0]
        colors = self._colors(mask_id, obj.k)
        n = self._datasets([mask_id]).get(mask_id)
        if n is None:
            raise ValueError(f"no mask image for {obj.where}: no DataSet<N> whose {INFO}<N>/{CHANNEL} 0 is named "
                             f"{mask_id}, the object's ImageMasksId")
        self._where = f"{DATASET}{n}/{LEVEL} 0/{TIME} {time}/{CHANNEL} 0"
        channel = f.get(self._where)
        ds = channel.get("Data") if isinstance(channel, h5py.Group) else None
        if not isinstance(ds, h5py.Dataset) or ds.ndim != 3 or ds.dtype.kind != "u":
            what = f"{ds.dtype} {list(ds.shape)}" if isinstance(ds, h5py.Dataset) else "missing"
            raise ValueError(f"{self._where}/Data, the mask image of {obj.where}, is {what}, not a 3D array of "
                             "unsigned integers (z, y, x)")
        self._ds = ds
        stored = tuple(int(v) for v in ds.shape)
        own = _image_size(channel.attrs, SIZE) or stored
        # the part of the image the mask image has voxels for, index for index
        self._held = tuple(min(a, b, c) for a, b, c in zip(self._size, own, stored))
        self._lut = self._table_of(obj, colors)
        top = _number(channel.attrs, "HistogramMax")
        if top is not None and top >= len(self._lut):
            raise ValueError(f"{self._where} holds values up to {top:g}, but the Label table of ImageMasksId {mask_id} "
                             f"describes the values 0..{len(self._lut) - 1}: this copy of the mask image is not the "
                             "one the scene describes")
        self.axes: str = AXES
        self.shape: tuple[int, ...] = self._size
        self.dtype: np.dtype = np.dtype(np.uint32)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = self._voxel_size() if voxel_size else None

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    # -- what the file says

    def _image_size_of_file(self) -> tuple[int, int, int]:
        """The size (z, y, x) of the file's image at full resolution: ImageSizeZ/Y/X of the first channel of
        DataSet/ResolutionLevel 0/TimePoint 0, else Z/Y/X of DataSetInfo/Image. The label is given on this grid."""
        f = self._f
        time = f.get(f"{DATASET}/{LEVEL} 0/{TIME} 0")
        channels = _numbered(time, CHANNEL, " ") if isinstance(time, h5py.Group) else []
        if not channels:
            raise ValueError(f"not an Imaris 5.5 image file: it has no {DATASET}/{LEVEL} 0/{TIME} 0/{CHANNEL} <n> "
                             f"group; its top level holds {_holds(f)}")
        image = f.get(f"{INFO}/Image")
        size = _image_size(time[f"{CHANNEL} {channels[0]}"].attrs, SIZE) \
            or (_image_size(image.attrs, ("Z", "Y", "X")) if isinstance(image, h5py.Group) else None)
        if size is None:
            raise ValueError(f"{DATASET}/{LEVEL} 0/{TIME} 0/{CHANNEL} {channels[0]} does not state its image size (no "
                             f"ImageSizeZ/Y/X, no Z/Y/X on {INFO}/Image), so the image cannot be told from the "
                             "padding Imaris stores around it")
        return size

    def _voxel_size(self) -> dict[str, float] | None:
        """nm per voxel of the file's image: the extent of DataSetInfo/Image, (ExtMax - ExtMin) in its Unit, over
        the image's size. None without a unit this snippet knows or without a positive extent on every axis."""
        image = self._f.get(f"{INFO}/Image")
        if not isinstance(image, h5py.Group):
            return None
        to_nm = UNIT_NM.get((_text(image.attrs, "Unit") or "").lower())
        if to_nm is None:
            return None
        out: dict[str, float] = {}
        for axis, n in zip(AXES, self._size):
            i = "xyz".index(axis)               # ExtMin0/ExtMax0 is x, 1 is y, 2 is z
            lo, hi = _number(image.attrs, f"ExtMin{i}"), _number(image.attrs, f"ExtMax{i}")
            if lo is None or hi is None or hi <= lo:
                return None
            out[axis] = float(f"{(hi - lo) / n * to_nm:.9g}")
        return out

    def _choose(self, wanted: object, numbers: list[int]) -> _Object:
        """The object params.object names: a folder (Cells3), else the Name the scene gives exactly one object."""
        if wanted is None and len(numbers) == 1:
            return _Object(self._content, numbers[0])       # nothing to choose
        if wanted is None:
            raise ValueError(f"params.object is required, the file has {len(numbers)} Cells objects; "
                             f"{self._offers(numbers)}")
        if not isinstance(wanted, str):
            raise ValueError(f"params.object {wanted!r} is not text (a folder as 'Cells0', or an object's name); "
                             f"{self._offers(numbers)}")
        key = wanted.strip()
        if key.startswith("Cells") and key[5:].isdecimal() and int(key[5:]) in numbers:
            return _Object(self._content, int(key[5:]))
        named = [k for k in numbers if isinstance(g := self._content.get(f"Cells{k}"), h5py.Group)
                 and (_text(g.attrs, "Name") or "") == key]
        if len(named) != 1:
            why = f"{len(named)} objects are named so" if named else "no folder and no object's name is that"
            raise ValueError(f"no Cells object for params.object {wanted!r} ({why}); {self._offers(numbers)}")
        return _Object(self._content, named[0])

    def _masks(self, mask_id: int, first: int) -> h5py.Group | None:
        """The ImageMasks<J> folder of the scene whose ImageMasksId is `mask_id`. J = `first` is looked at first:
        Imaris writes ImageMasks<K> for Cells<K> in the test file, and the id decides, not the number."""
        numbers = _folders(self._content, "ImageMasks")
        for j in sorted(numbers, key=lambda j: j != first):
            group = self._content.get(f"ImageMasks{j}")
            if isinstance(group, h5py.Group) and _text(group.attrs, "ImageMasksId") == str(mask_id):
                return group
        return None

    def _colors(self, mask_id: int, first: int) -> np.ndarray:
        """The Label table of a mask image: rows (Label, Color), a voxel of value Color being inside region Label."""
        group = self._masks(mask_id, first)
        table = _table(group, "Label", ("Label", "Color")) if group is not None else None
        if table is None:
            raise ValueError(f"{CONTENT} has no ImageMasks<J> folder with ImageMasksId {mask_id} and a table Label of "
                             "(Label, Color) rows, which says what the values of the mask image stand for")
        if len(table) and (int(table["Color"].min()) < 0 or int(table["Color"].max()) >= COLORS):
            raise ValueError(f"the Label table of ImageMasksId {mask_id} has colors {int(table['Color'].min())}.."
                             f"{int(table['Color'].max())}, outside 0..{COLORS - 1}")
        return table

    def _datasets(self, mask_ids: list[int]) -> dict[int, int]:
        """For each mask image id, the highest N of the DataSet<N> whose DataSetInfo<N>/Channel 0 has it as Name.
        Looked up from the last data set down, and no further than needed: each save appends a copy of every mask
        image, so the copies the scene describes are the last ones."""
        f = self._f
        count = _number(f.attrs, "NumberOfDataSets")
        last = int(count) - 1 if count is not None and count >= 1 else -1
        if last < 0:        # the root does not say: the highest DataSet<N> it holds
            last = max((int(n[len(DATASET):]) for n in f if n.startswith(DATASET) and n[len(DATASET):].isdecimal()),
                       default=0)
        wanted, found = {str(m): m for m in mask_ids}, {}
        for n in range(last, 0, -1):
            if len(found) == len(wanted):
                break
            channel = f.get(f"{INFO}{n}/{CHANNEL} 0")
            name = _text(channel.attrs, "Name") if isinstance(channel, h5py.Group) else None
            if name in wanted and wanted[name] not in found:
                found[wanted[name]] = n
        return found

    def _table_of(self, obj: _Object, colors: np.ndarray) -> np.ndarray:
        """value of the mask image -> 1 + ID of the cell it is in, 0 for a value in no cell of the object; the
        highest ID for a value that is in several."""
        size = int(colors["Color"].max()) + 1 if len(colors) else 1
        lut = np.zeros(size, dtype=np.uint32)
        order = np.argsort(obj.ids, kind="stable")
        cell_of = dict(zip(obj.labels[order].tolist(), (obj.ids[order] + 1).tolist()))   # label -> 1 + ID
        hit = np.isin(colors["Label"], obj.labels)
        for label, color in zip(colors["Label"][hit].tolist(), colors["Color"][hit].tolist()):
            lut[color] = max(int(lut[color]), cell_of[label])
        if not lut.any():
            raise ValueError(f"no value of the mask image stands for a cell of {obj.where}: the Label table names "
                             f"none of its {len(obj.ids)} cells' labels (IDMaskImageIndex)")
        return lut

    def _offers(self, numbers: list[int]) -> str:
        """The Cells objects a binding can name: folder, name, cells, the voxels they cover, the mask image they
        are stored in and the label values on them."""
        objs: list[_Object] = []
        rows: list[str] = []
        for k in numbers[:LISTED]:
            try:
                objs.append(_Object(self._content, k))
            except ValueError as e:
                rows.append(f"Cells{k}: unreadable ({e})")
        found = self._datasets(sorted({m for o in objs for m in o.mask_ids}))
        total = int(np.prod(self._size))
        for o in objs:
            row = f"{o.folder} name {_shown(o.name)}: {len(o.ids)} cells"
            if len(o.ids):
                row += f" (IDs {int(o.ids.min())}..{int(o.ids.max())})"
            masks = self._masks(o.mask_ids[0], o.k) if len(o.mask_ids) == 1 else None
            stats = _table(masks, "MaskStatistics", ("NumberOfVoxels",)) if masks is not None else None
            if stats is not None and len(o.labels) and 0 <= int(o.labels.min()) and int(o.labels.max()) < len(stats):
                voxels = int(stats["NumberOfVoxels"][o.labels].sum())
                row += f" of {voxels} voxels in all ({voxels / total:.3g} of the image)"
            if o.nuclei:
                row += f", {o.nuclei} nuclei (not read)"
            for m in o.mask_ids:
                row += f", mask image {m} = " + (f"{DATASET}{found[m]}" if m in found else "no DataSet<N>")
            rows.append(f"{row}, {o.label_values()}")
        rows += [f"Cells{k}" for k in numbers[LISTED:]]
        return (f"Cells objects of {CONTENT} (image z, y, x {list(self._size)}; name one by its folder or its name): "
                + "; ".join(rows))

    # -- voxels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index: list[int | slice] = []       # what is read of the mask image
        place: list[slice] = []             # per kept axis: where that goes in the block, read forwards
        undo: list[slice] = []              # per kept axis: reverse what was read forwards
        shape: list[int] = []
        inside = True
        for a, n, held in zip(self.axes, self.shape, self._held):
            sel = region.get(a, slice(None))
            if not isinstance(sel, slice):
                i = range(n)[sel]           # IndexError when out of range, like numpy
                inside = inside and i < held
                index.append(i)
                continue
            r = range(n)[sel]
            backwards = len(r) > 0 and r.step < 0
            r = r[::-1] if backwards else r
            kept = len(range(r.start, min(r.stop, held), r.step)) if len(r) else 0    # the rest is past the mask
            index.append(slice(r.start, r.start + kept * r.step, r.step) if kept else slice(0, 0))
            place.append(slice(0, kept))
            undo.append(slice(None, None, -1) if backwards else slice(None))
            shape.append(len(r))
            inside = inside and kept > 0
        out = np.zeros(shape, dtype=np.uint32)
        if inside:
            values = np.asarray(self._ds[tuple(index)])
            if values.size and int(values.max()) >= len(self._lut):
                raise ValueError(f"{self._where}/Data holds the value {int(values.max())}, which the Label table of "
                                 f"its ImageMasks folder (values 0..{len(self._lut) - 1}) does not describe")
            out[tuple(place)] = self._lut[values]
        return np.ascontiguousarray(out[tuple(undo)])


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one file, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        try:
            fh: BinaryIO = io.open(url)
            f, access = h5py.File(fh, "r"), "chunk"
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            path: Path = io.fetch(url)
            f, access = h5py.File(path, "r", locking=False), "file"
    except OSError as e:
        if "signature" not in str(e):
            raise
        raise ValueError(f"{url} is not an HDF5 file, so not an Imaris 5.5 image (.ims files written before "
                         "Imaris 5.5 are another format, which this snippet does not read)") from e
    params = src.params
    try:
        return _Cells(f, params.get("object"), access, not params.get("ignore_voxel_size", False))
    except Exception:
        f.close()
        raise
