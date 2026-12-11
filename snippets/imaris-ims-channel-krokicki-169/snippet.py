"""One channel of an Imaris image file (.ims, the HDF5 "Imaris 5.5" format) from a zip member or a plain URL, as zyx.

An .ims file holds its image as DataSet/ResolutionLevel L/TimePoint T/Channel C/Data, one 3D array (z, y, x) per
channel, time point and resolution level. Two things about it are not what a generic HDF5 reader assumes:

- the stored array is padded to whole chunks. The image's own size is written beside it: ImageSizeZ/Y/X on the
  Channel group (every level), and Z/Y/X on DataSetInfo/Image (level 0). This snippet reports that size and never
  reads the padding;
- every attribute is text stored as an array of single characters ('2', '1', '4', '0'), numbers included.

The voxel size comes from DataSetInfo/Image: (ExtMax - ExtMin) / size per axis, in its Unit.
"""
from pathlib import Path
from typing import BinaryIO, Callable

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imaris-ims-channel-krokicki-169"
AXES = "zyx"                                    # the order Imaris stores Data in, and the order it is presented in
DATASET, INFO = "DataSet", "DataSetInfo"
LEVEL, TIME, CHANNEL = "ResolutionLevel", "TimePoint", "Channel"
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
LISTED = 40                                     # channels, levels or time points named in an error
TEXT = 60                                       # characters kept of a name the file states
UNDESCRIBED = "(description not specified)"     # what Imaris writes for a channel nobody described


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


def _shown(text: str | None) -> str:
    """Text the file states, as an error shows it: one line, cut."""
    clean = "".join(ch if ch.isprintable() else " " for ch in (text or "")).strip()
    return repr(clean[:TEXT] + ("..." if len(clean) > TEXT else ""))


def _numbered(group: h5py.Group, prefix: str) -> list[int]:
    """The numbers n of the subgroups named '<prefix> <n>', ascending."""
    found: list[int] = []
    for name in group:
        head, _, tail = name.rpartition(" ")
        if head == prefix and tail.isdecimal() and isinstance(group.get(name), h5py.Group):
            found.append(int(tail))
    return sorted(found)


def _listed(rows: list[str]) -> str:
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return ("; ".join(rows[:LISTED]) or "none") + more


def _whole(value: object, name: str, offers: Callable[[], str]) -> int:
    """A param that counts (a channel, level or time point number) as an int; 3.0 and '3' are taken too, as a
    binding that went through JSON or a form may write them. `offers` says what the file has, for the error."""
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value.strip())
    elif isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"params.{name} {value!r} is not a whole number from 0; {offers()}")
    return value


def _image_size(attrs: h5py.AttributeManager, names: tuple[str, str, str]) -> tuple[int, int, int] | None:
    """An image size (z, y, x) from three attributes; None unless all three are whole numbers above 0."""
    size: list[int] = []
    for name in names:
        v = _number(attrs, name)
        if v is None or v < 1 or v != int(v):
            return None
        size.append(int(v))
    return size[0], size[1], size[2]


def _values(channel: h5py.Group, dtype: np.dtype) -> str:
    """What Imaris's stored histogram says a channel holds: how many different values in which range, and for a
    channel of at most 4 values (a mask) each value's share of the voxels, so that an image, a large mask and a
    small one can be told apart without reading voxels. Empty when the file has no usable histogram."""
    hist = channel.get("Histogram")
    lo, hi = _number(channel.attrs, "HistogramMin"), _number(channel.attrs, "HistogramMax")
    if not isinstance(hist, h5py.Dataset) or hist.ndim != 1 or not 0 < hist.shape[0] <= 1 << 16 or lo is None \
            or hi is None or hist.dtype.kind not in "iuf":
        return ""
    counts = np.asarray(hist[()], dtype=np.float64)
    filled = np.flatnonzero(counts > 0)
    if filled.size == 0:
        return ""
    bins = int(hist.shape[0])
    # one bin per value when the bins span the integer range min..max; then the filled bins are the values stored
    if dtype.kind in "iu" and lo == int(lo) and hi == int(hi) and hi - lo == bins - 1:
        first, last = int(lo) + int(filled[0]), int(lo) + int(filled[-1])
        if filled.size <= 4:        # a mask or a few classes: each value with its share of the voxels counted
            shares = ", ".join(f"{int(lo) + int(i)} ({counts[i] / counts.sum():.3g} of the voxels)" for i in filled)
            return f", stored values {shares} only"
        return f", {filled.size} different stored values in {first}..{last}"
    return f", values in {lo:g}..{hi:g} ({filled.size} of {bins} histogram bins filled)"


class _Channel:
    def __init__(self, f: h5py.File, channel: object, level: object, timepoint: object, access: str,
                 voxel_size: bool) -> None:
        self._f = f
        root = f.get(DATASET)
        levels = _numbered(root, LEVEL) if isinstance(root, h5py.Group) else []
        if not levels:
            raise ValueError(f"not an Imaris 5.5 file: it has no {DATASET}/{LEVEL} <n> group; its top level holds "
                             f"{_listed([_shown(n) for n in sorted(f)])}")
        info = f.get(INFO)
        image = info.get("Image") if isinstance(info, h5py.Group) else None
        self._info: h5py.Group | None = info if isinstance(info, h5py.Group) else None
        self._image: h5py.Group | None = image if isinstance(image, h5py.Group) else None

        # what the file offers is put together only for an error (the channel list reads every histogram)
        def offers_levels() -> str:
            return self._offers_levels(root, levels)

        level = _whole(level, "resolution_level", offers_levels)
        if level not in levels:
            raise ValueError(f"no {LEVEL} {level} in the file; {offers_levels()}")
        level_group = root[f"{LEVEL} {level}"]
        times = _numbered(level_group, TIME)

        def offers_times() -> str:
            return f"time points of {LEVEL} {level}: {_listed([str(t) for t in times])}"

        timepoint = _whole(timepoint, "timepoint", offers_times)
        if timepoint not in times:
            raise ValueError(f"no {TIME} {timepoint} in {LEVEL} {level}; {offers_times()}")
        time_group = level_group[f"{TIME} {timepoint}"]
        channels = _numbered(time_group, CHANNEL)

        def offers() -> str:
            return self._offers_channels(time_group, channels, level, timepoint)

        if channel is None and len(channels) == 1:
            channel = channels[0]               # nothing to choose
        elif channel is None:
            raise ValueError(f"params.channel is required, the file has {len(channels)} channels; {offers()}")
        channel = _whole(channel, "channel", offers)
        if channel not in channels:
            raise ValueError(f"no {CHANNEL} {channel} in {LEVEL} {level}/{TIME} {timepoint}; {offers()}")
        group = time_group[f"{CHANNEL} {channel}"]
        self._where = f"{DATASET}/{LEVEL} {level}/{TIME} {timepoint}/{CHANNEL} {channel}"
        ds = group.get("Data")
        if not isinstance(ds, h5py.Dataset) or ds.ndim != 3 or ds.dtype.kind not in "iuf":
            what = f"{ds.dtype} {list(ds.shape)}" if isinstance(ds, h5py.Dataset) else "missing"
            raise ValueError(f"{self._where}/Data is {what}, not a 3D array of numbers (z, y, x); {offers()}")
        self._ds = ds
        stored = tuple(int(n) for n in ds.shape)
        size = self._size(group, level, stored)
        self.axes: str = AXES
        self.shape: tuple[int, ...] = size
        self.dtype: np.dtype = np.dtype(ds.dtype)
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = self._voxel_size(size) if voxel_size else None

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    # -- what the file says

    def _size(self, group: h5py.Group, level: int, stored: tuple[int, ...]) -> tuple[int, int, int]:
        """The image's size (z, y, x) at this level, which the stored array is padded beyond: ImageSizeZ/Y/X of the
        Channel group, and at level 0 Z/Y/X of DataSetInfo/Image as well. The two must agree, and fit the array."""
        own = _image_size(group.attrs, ("ImageSizeZ", "ImageSizeY", "ImageSizeX"))
        whole = _image_size(self._image.attrs, ("Z", "Y", "X")) if level == 0 and self._image is not None else None
        if own is not None and whole is not None and own != whole:
            raise ValueError(f"the file states two sizes (z, y, x) for {self._where}: ImageSize {list(own)} on the "
                             f"channel and {list(whole)} on {INFO}/Image; the array is stored as {list(stored)}")
        size = own or whole
        if size is None:
            raise ValueError(f"{self._where} does not state its image size (no ImageSizeZ/Y/X on the group"
                             f"{f', no Z/Y/X on {INFO}/Image' if level == 0 else ''}); the array is stored as "
                             f"{list(stored)}, which Imaris pads to whole chunks, so the image cannot be told from "
                             "the padding")
        if any(n > s for n, s in zip(size, stored)):
            raise ValueError(f"{self._where} states an image of {list(size)} (z, y, x) but stores only "
                             f"{list(stored)}")
        return size

    def _voxel_size(self, size: tuple[int, int, int]) -> dict[str, float] | None:
        """nm per voxel: the extent of DataSetInfo/Image, (ExtMax - ExtMin) in its Unit, over the image's size at
        this level. None without a unit this snippet knows or without a positive extent on every axis."""
        if self._image is None:
            return None
        attrs = self._image.attrs
        to_nm = UNIT_NM.get((_text(attrs, "Unit") or "").lower())
        if to_nm is None:
            return None
        out: dict[str, float] = {}
        for axis, n in zip(AXES, size):
            i = "xyz".index(axis)               # ExtMin0/ExtMax0 is x, 1 is y, 2 is z
            lo, hi = _number(attrs, f"ExtMin{i}"), _number(attrs, f"ExtMax{i}")
            if lo is None or hi is None or hi <= lo:
                return None
            # the extents are decimal text (17.12): 9 significant digits drop the noise of the division
            out[axis] = float(f"{(hi - lo) / n * to_nm:.9g}")
        return out

    def _offers_levels(self, root: h5py.Group, levels: list[int]) -> str:
        rows: list[str] = []
        for n in levels[:LISTED]:
            shape = "size not stated"
            for t in _numbered(root[f"{LEVEL} {n}"], TIME)[:1]:
                time_group = root[f"{LEVEL} {n}/{TIME} {t}"]
                for c in _numbered(time_group, CHANNEL)[:1]:
                    size = _image_size(time_group[f"{CHANNEL} {c}"].attrs, ("ImageSizeZ", "ImageSizeY", "ImageSizeX"))
                    if size is None and n == 0 and self._image is not None:
                        size = _image_size(self._image.attrs, ("Z", "Y", "X"))
                    shape = str(list(size)) if size else shape
            rows.append(f"{n} {shape}")
        rows += [str(n) for n in levels[LISTED:]]
        return f"resolution levels (z, y, x): {_listed(rows)}"

    def _offers_channels(self, time_group: h5py.Group, channels: list[int], level: int, timepoint: int) -> str:
        """The channels a binding can name: number, the name and description DataSetInfo gives it, dtype, and what
        the stored histogram says about its values."""
        rows: list[str] = []
        for c in channels[:LISTED]:
            group = time_group[f"{CHANNEL} {c}"]
            ds = group.get("Data")
            meta = self._info.get(f"{CHANNEL} {c}") if self._info is not None else None
            row = str(c)
            if isinstance(meta, h5py.Group):
                name, description = _text(meta.attrs, "Name"), _text(meta.attrs, "Description")
                row += f" name {_shown(name)}"
                if description and description not in (name, UNDESCRIBED):
                    row += f" description {_shown(description)}"
            if isinstance(ds, h5py.Dataset):
                row += f", {ds.dtype}{_values(group, np.dtype(ds.dtype))}"
            rows.append(row)
        rows += [str(c) for c in channels[LISTED:]]
        return f"channels of {LEVEL} {level}/{TIME} {timepoint}: {_listed(rows)}"

    # -- voxels

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index: list[int | slice] = []
        undo: list[slice] = []          # per kept axis: reverse what was read forwards
        for a, n in zip(self.axes, self.shape):     # the image's size, so no index reaches the padding
            sel, backwards = _index(region.get(a, slice(None)), n)
            index.append(sel)
            if isinstance(sel, slice):
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])
        return np.ascontiguousarray(block[tuple(undo)])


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
        return _Channel(f, params.get("channel"), params.get("resolution_level", 0), params.get("timepoint", 0),
                        access, not params.get("ignore_voxel_size", False))
    except Exception:
        f.close()
        raise
