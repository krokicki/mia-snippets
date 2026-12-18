"""One frame of a YeaZ mask file (HDF5) from a zip member or a plain URL, presented as a uint32 label.

YeaZ (the yeast segmentation and tracking tool) keeps the masks of a time-lapse in one HDF5 file: a group per
field of view, `FOV0`, `FOV1`, ..., and in it one 2-D dataset per frame, `T0`, `T1`, ..., stored (y, x). A pixel
is 0 for the background or the number of the cell it belongs to, which tracking keeps the same from frame to
frame. The file carries no attribute: no voxel size, no axis names.

Written for zenodo-18670420 (YeaZ / LYN-track yeast tracking and lineage), whose 24 mask files store the same
kind of frame in five dtypes: uint16 and float64 mixed inside one file (the frames YeaZ wrote and the ones that
were corrected by hand afterwards), int16, int32 and int64 in others. A label is of an integer type (SPEC
section 2), and the frames of one movie are one kind of thing, so every frame is presented as uint32:

- the values are handed on unchanged, never rounded or clipped;
- every block a read returns is checked: a value that is not a whole number, not finite, below 0 or beyond
  uint32 is refused with the values that were met. A negative value has no meaning in a YeaZ mask (0 is the
  background, cells count from 1), and none of the 24 files holds one, so it is refused rather than given one;
- a missing `key`, or one that is not a frame of the file, is refused with the file's frames: each field of
  view with its frame numbers, their stored dtypes and shapes.
"""
import re
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-yeaz-frame-mask-i1105"
IDS = np.dtype("uint32")                    # what every frame is presented as
IDS_MAX = int(np.iinfo(IDS).max)
KEY = re.compile(r"/?(FOV\d+)/(T\d+)")      # a frame's HDF5 path
FOV = re.compile(r"FOV(\d+)")
FRAME = re.compile(r"T(\d+)")
FOVS_LISTED = 8                             # an error names this many fields of view,
RUNS_LISTED = 12                            # this many runs of like frames in each,
OTHERS_LISTED = 8                           # this many objects that are not frames,
VALUES_LISTED = 8                           # and this many values that are not cell numbers


class _Frame:
    def __init__(self, f: h5py.File, key: object, access: str) -> None:
        self._f = f
        if key is None:
            raise ValueError("params.key is needed: the frame to read, as its HDF5 path FOV<n>/T<t>, e.g. "
                             f"'FOV0/T0' (a label takes the T of the raw frame it pairs with). {_offers(f)}")
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError(f"params.key {key!r} is not the path of a frame, FOV<n>/T<t>, e.g. 'FOV0/T0'. "
                             f"{_offers(f)}")
        key = key.lstrip("/")
        ds = f.get(key)
        if not isinstance(ds, h5py.Dataset):
            raise KeyError(f"no frame {key!r} in the file. {_offers(f)}")
        if ds.ndim != 2 or ds.dtype.kind not in "biuf":
            raise ValueError(f"frame {key!r} is {ds.dtype} {list(ds.shape)}, not a 2-D array of numbers stored "
                             f"(y, x), which is what a YeaZ mask is. {_offers(f)}")
        self._ds, self._key = ds, key
        self.axes: str = "yx"
        self.shape: tuple[int, ...] = tuple(int(n) for n in ds.shape)
        self.dtype: np.dtype = IDS
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")
        self.voxel_size_nm: dict[str, float] | None = None      # a YeaZ mask file states none

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        index: list[int | slice] = []
        undo: list[slice] = []          # per axis the block keeps: reverse what was read forwards
        for a, n in zip(self.axes, self.shape):
            sel, backwards = _index(region.get(a, slice(None)), n)
            index.append(sel)
            if isinstance(sel, slice):
                undo.append(slice(None, None, -1) if backwards else slice(None))
        block = np.asarray(self._ds[tuple(index)])
        if undo:                        # a single pixel (y and x both an index) stays a 0-d array
            block = block[tuple(undo)]
        return _ids(block, self._key)


def _ids(block: np.ndarray, key: str) -> np.ndarray:
    """A block of a frame as uint32, each value unchanged. A value that is not 0 or a cell number (a fraction,
    NaN, an infinity, a negative number, one beyond uint32) is refused with the values met: nothing is rounded
    or clipped."""
    kind, stored = block.dtype.kind, block.dtype
    if kind == "f":
        with np.errstate(invalid="ignore"):
            fits = np.isfinite(block) & (block == np.rint(block)) & (block >= 0) & (block <= IDS_MAX)
    elif kind == "i":
        fits = block >= 0
        if stored.itemsize > IDS.itemsize:
            fits &= block <= IDS_MAX
    elif kind == "u" and stored.itemsize > IDS.itemsize:
        fits = block <= IDS_MAX
    else:                               # bool, uint8, uint16, uint32: every value is one uint32 holds
        return block.astype(IDS, order="C")
    if not fits.all():
        bad = block[~fits]
        met = np.unique(bad[:1_000_000])        # NaN is listed once: unique puts the NaNs together
        shown = ", ".join(repr(v.item()) for v in met[:VALUES_LISTED])
        more = f" and {len(met) - VALUES_LISTED} more" if len(met) > VALUES_LISTED else ""
        raise ValueError(f"frame {key!r} ({stored}) is no mask of cell numbers: {int(bad.size)} of {block.size} "
                         f"values in the region read are not whole numbers 0..{IDS_MAX}: {shown}{more}. A YeaZ "
                         "mask holds 0 for the background and the number of its cell elsewhere; a fraction, a "
                         "NaN or a negative value has no meaning there and is not rounded, clipped or mapped to "
                         "one")
    return block.astype(IDS, order="C")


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


def _offers(f: h5py.File) -> str:
    """The file's frames as an error names them: each field of view with its frame numbers and, run by run of
    consecutive frames stored alike, their dtype and shape. Every frame is counted, however many there are."""
    fovs: list[tuple[int, str, list[tuple[int, str, str, list[int]]]]] = []
    others: list[str] = []
    for name in f:
        group = f.get(name)
        number = FOV.fullmatch(name)
        if number is None or not isinstance(group, h5py.Group):
            others.append(name)
            continue
        frames: list[tuple[int, str, str, list[int]]] = []
        for child in group:
            ds = group.get(child)
            t = FRAME.fullmatch(child)
            if t is None or not isinstance(ds, h5py.Dataset):
                others.append(f"{name}/{child}")
                continue
            frames.append((int(t.group(1)), child, str(ds.dtype), [int(n) for n in ds.shape]))
        fovs.append((int(number.group(1)), name, sorted(frames)))
    rows = [_fov(name, frames) for _, name, frames in sorted(fovs)[:FOVS_LISTED]]
    if len(fovs) > FOVS_LISTED:
        rows.append(f"and {len(fovs) - FOVS_LISTED} more fields of view")
    text = ("The file's frames (key FOV<n>/T<t>; stored dtype and shape [y, x]): " + "; ".join(rows) if rows else
            "The file holds no frame: no group FOV<n> with datasets T<t>, so it is not a YeaZ mask file")
    if others:
        more = f" and {len(others) - OTHERS_LISTED} more" if len(others) > OTHERS_LISTED else ""
        text += f". Not frames, and not read: {', '.join(others[:OTHERS_LISTED])}{more}"
    return text


def _fov(name: str, frames: list[tuple[int, str, str, list[int]]]) -> str:
    """One field of view: its frames as runs of consecutive numbers stored with one dtype and one shape."""
    if not frames:
        return f"{name}: no frame"
    runs: list[list[tuple[int, str, str, list[int]]]] = []
    for frame in frames:
        last = runs[-1][-1] if runs else None
        if last is not None and frame[0] == last[0] + 1 and frame[2:] == last[2:]:
            runs[-1].append(frame)
        else:
            runs.append([frame])
    shapes = {tuple(frame[3]) for frame in frames}
    one_shape = len(shapes) == 1

    def span(run: list[tuple[int, str, str, list[int]]]) -> str:
        names = run[0][1] if len(run) == 1 else f"{run[0][1]}..{run[-1][1]}"
        return f"{names} {run[0][2]}" + ("" if one_shape else f" {run[0][3]}")

    listed = ", ".join(span(run) for run in runs[:RUNS_LISTED])
    more = f" and {len(runs) - RUNS_LISTED} more runs up to {frames[-1][1]}" if len(runs) > RUNS_LISTED else ""
    count = f"{len(frames)} frame{'s' if len(frames) != 1 else ''}"
    return f"{name}: {count}{f', each {frames[0][3]}' if one_shape else ''}: {listed}{more}"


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
        raise ValueError(f"{NAME} reads one frame of one YeaZ mask file, got {len(src.urls)} urls; bind each "
                         "frame as an array of its own, with the file's url and the frame's key")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    return _Frame(f, src.params.get("key"), access)
