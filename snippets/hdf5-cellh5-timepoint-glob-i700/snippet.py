"""One timepoint of the movie in each CellH5 file (.ch5, the HDF5 layout CellCognition writes), from plain urls or
a glob over an HTTP directory: one file per z plane, in sorted name order.

A CellH5 file keeps a position's images as one dataset
`sample/<s>/plate/<plate>/experiment/<well>/position/<n>/image/channel`, stored as (channel, time, z, y, x). The
plate and well are part of that path, so the snippet finds the dataset itself: the one position of the file that
holds an image. An `Array` has no time axis, so `params.t` fixes the frame; a channel or z axis of one entry is
dropped. With several files (the wells of a plate) the array is `zyx`, z being the files: a stack of independent
fields of view at the same frame, not depth.

Files are read with h5py through `io.open` (range requests), staged whole with `io.fetch` where a file cannot be
read by range. `open_array` opens the first file only; `read` opens the files of the planes it is asked for,
checks each against the first and reads the region asked for, so h5py decodes only the chunks it covers.
"""
from itertools import islice
from pathlib import Path
from typing import BinaryIO, Iterator

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

LISTED = 20             # channels or folders named in an error
LOOK = 8                # positions of a file looked at for its image: a per-position file has one
LEVELS = ("sample", "plate", "experiment", "position")      # CellH5: <level>/<name> under each other, in this order
IMAGE = "image/channel"                                     # a position's pixels, stored (c, t, z, y, x)
STORED = "(channel, time, z, y, x)"

Index = int | slice


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses (not HDF5, or cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


def _member(group: h5py.Group, name: str) -> h5py.Group | h5py.Dataset | None:
    """A group's member, or None where there is none or it cannot be reached (a link into another file, as a
    plate's file may have to its per-position files, which a file read by itself does not have)."""
    try:
        got = group.get(name)
    except (KeyError, OSError, RuntimeError):
        return None
    return got if isinstance(got, (h5py.Group, h5py.Dataset)) else None


def _names(group: h5py.Group) -> list[str]:
    return sorted(group.keys())


def _positions(f: h5py.File, path: str = "", depth: int = 0) -> Iterator[str]:
    """The HDF5 path of each position group, sample/<s>/plate/<p>/experiment/<w>/position/<n>, in name order. A
    generator: in a plate's file the wells lie far apart, so the caller stops after the few it needs."""
    group = _member(f, path + LEVELS[depth])
    if isinstance(group, h5py.Group):
        for name in _names(group):
            below = f"{path}{LEVELS[depth]}/{name}"
            if depth + 1 == len(LEVELS):
                yield below
            else:
                yield from _positions(f, below + "/", depth + 1)


def _looked(f: h5py.File) -> tuple[list[str], str]:
    """The first LOOK positions of the file, and, where it has more, a note saying so with the size of the level
    that branches (a plate's wells)."""
    walk = _positions(f)
    positions = list(islice(walk, LOOK))
    if next(walk, None) is None:
        return positions, ""
    path = ""
    for level in LEVELS:
        group = _member(f, path + level)
        if not isinstance(group, h5py.Group) or len(group) != 1:
            members = f"; {path}{level} has {len(group)} members" if isinstance(group, h5py.Group) else ""
            return positions, f" (only the first {LOOK} positions were looked at{members})"
        path += f"{level}/{_names(group)[0]}/"
    return positions, f" (only the first {LOOK} positions were looked at)"


def _describe(ds: h5py.Dataset) -> str:
    try:
        return f"{ds.dtype} {list(ds.shape)}"
    except (TypeError, ValueError):         # a type h5py has no numpy dtype for
        return f"{list(ds.shape)} of a type h5py does not read"


def _offers(f: h5py.File) -> str:
    """What the file holds for a binding to choose from: the image dataset of each position, or what a position
    without one holds instead."""
    positions, note = _looked(f)
    if not positions:
        return (f"the file has no {'/'.join(f'{level}/<name>' for level in LEVELS)} group, so it is not a CellH5 "
                f"file; its root holds: {', '.join(_names(f)[:LISTED]) or 'nothing'}")
    images: list[str] = []
    without: list[str] = []
    for path in positions:
        ds = _member(f, f"{path}/{IMAGE}")
        if isinstance(ds, h5py.Dataset):
            images.append(f"{path}/{IMAGE} ({_describe(ds)})")
        elif len(without) < 3:                              # enough to show what such a position is
            position = _member(f, path)
            image = _member(position, "image") if isinstance(position, h5py.Group) else None
            inside = (f"its image group holds: {', '.join(_names(image)) or 'nothing'}"
                      if isinstance(image, h5py.Group) else
                      f"it holds: {', '.join(_names(position)) or 'nothing'}"
                      if isinstance(position, h5py.Group) else "it is a link this file does not resolve")
            without.append(f"{path} ({inside})")
    if not images:
        return (f"none of the file's {len(positions)} position(s){note} holds an {IMAGE} dataset: a file without "
                f"pixels (object tables only, or links to per-position files); e.g. {'; '.join(without)}")
    return (f"the file's image datasets, stored {STORED} (dtype, shape), in {len(images)} of {len(positions)} "
            f"position(s){note}: {', '.join(images)}")


def _channels(f: h5py.File) -> str:
    """The channel names CellH5 keeps in definition/image/channel, in the order of the channel axis."""
    table = _member(f, "definition/image/channel")
    try:
        names = [n.decode("utf-8", "replace") if isinstance(n, bytes) else str(n)
                 for n in np.asarray(table["channel_name"]).ravel()[:LISTED]]
    except (TypeError, ValueError, KeyError, OSError):
        return "the file names no channels"
    return "channels by index: " + ", ".join(f"{i}: {name!r}" for i, name in enumerate(names))


def _runs(flags: np.ndarray) -> str:
    """The indices where flags is true, as runs: '0-45, 47-92'."""
    runs: list[str] = []
    start: int | None = None
    for i, on in enumerate([*flags.tolist(), False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            runs.append(str(start) if i - 1 == start else f"{start}-{i - 1}")
            start = None
    return ", ".join(runs) or "none"


class _File:
    """One CellH5 file and its image dataset, checked to be one this snippet reads: numbers, rank 5, not empty."""

    def __init__(self, io: IO, url: str, key: str | None) -> None:
        self.url = url
        self._fh: BinaryIO | None = None
        self.f: h5py.File | None = None
        try:
            try:
                self._fh = io.open(url)
                self.f, self.staged = _hdf5(self._fh, url), False
            except NeedsFetch:      # a server without Range, or a deflated zip member: stage the whole file
                self.f, self.staged = _hdf5(io.fetch(url), url), True
            self.ds: h5py.Dataset = self._dataset(self.f, key)
        except Exception:
            self.close()
            raise
        self.shape: tuple[int, ...] = tuple(int(n) for n in self.ds.shape)      # (c, t, z, y, x)
        self.dtype: np.dtype = np.dtype(self.ds.dtype).newbyteorder("=")        # big-endian values come out native

    def _dataset(self, f: h5py.File, key: str | None) -> h5py.Dataset:
        url = self.url
        if key is None:
            positions, more = _looked(f)
            found = [ds for ds in (_member(f, f"{path}/{IMAGE}") for path in positions)
                     if isinstance(ds, h5py.Dataset)]
            if len(found) != 1 or more:
                which = ("holds the images of several positions, and params.key says which one is read (it is "
                         "read from every file the urls name)" if found else "holds no image this snippet finds")
                raise ValueError(f"{url} {which}: {_offers(f)}")
            ds = found[0]
        else:
            if not isinstance(key, str) or not key:
                raise ValueError(f"params.key must be the HDF5 path of an image dataset, got {key!r}. In {url}: "
                                 f"{_offers(f)}")
            ds = _member(f, key)
            if not isinstance(ds, h5py.Dataset):
                what = "is a group, not a dataset" if isinstance(ds, h5py.Group) else "is not in the file"
                raise KeyError(f"{url}: params.key {key!r} {what}; {_offers(f)}")
        try:
            numbers = ds.dtype.kind in "biuf"
        except (TypeError, ValueError):
            numbers = False
        if not numbers or ds.ndim != 5 or 0 in ds.shape:
            raise ValueError(f"{url}: dataset {ds.name!r} is {_describe(ds)}; a CellH5 image is a rank 5 array of "
                             f"numbers stored {STORED}, not empty; {_offers(f)}")
        return ds

    def written(self) -> np.ndarray | None:
        """CellH5's `valid` attribute: per frame, whether CellCognition wrote it (a frame it did not write reads
        as the fill value). None where the dataset has no such flag per frame."""
        try:
            flags = np.asarray(self.ds.attrs["valid"]).ravel()
            return flags != 0 if flags.size == self.shape[1] and flags.dtype.kind in "biuf" else None
        except (KeyError, TypeError, ValueError, OSError):
            return None

    def read(self, c: Index, t: int, z: Index, y: Index, x: Index) -> np.ndarray:
        """The dataset at [c, t, z, y, x] as numpy would index it. h5py takes slices with a positive step only,
        so a reversed one is read forwards and turned round."""
        index: list[Index] = []
        undo: list[slice] = []
        for sel, n in zip((c, t, z, y, x), self.shape):
            if not isinstance(sel, slice):
                index.append(range(n)[sel])         # IndexError when out of range, like numpy
                continue
            r = range(n)[sel]
            if len(r) == 0:
                index.append(slice(0, 0))
                undo.append(slice(None))
            elif r.step > 0:
                index.append(slice(r[0], r[-1] + 1, r.step))
                undo.append(slice(None))
            else:
                index.append(slice(r[-1], r[0] + 1, -r.step))
                undo.append(slice(None, None, -1))
        block = np.asarray(self.ds[tuple(index)])
        return np.array(block[tuple(undo)], dtype=self.dtype, order="C")

    def close(self) -> None:
        for handle in (self.f, self._fh):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass


def _index(value: object, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"params.{name} must be an integer (a 0-based index), got {value!r}")
    return value


class _Timepoint:
    """Frame `t` of each file's movie. The last file opened is kept open, so the patches of one plane open it
    once."""
    voxel_size_nm = None        # CellH5 states no unit for its voxel_size field: see the README

    def __init__(self, io: IO, urls: list[str], params: dict) -> None:
        self._io, self._urls, self._key = io, urls, params.get("key")
        t, channel = _index(params.get("t"), "t"), _index(params.get("channel"), "channel")
        first = _File(io, urls[0], self._key)
        self._last: tuple[int, _File] = (0, first)
        try:
            self._c, frames, self._depth, height, width = first.shape
            self._first: tuple[int, ...] = first.shape
            self.dtype: np.dtype = first.dtype
            where = f"{urls[0]}: image {first.ds.name!r}, {first.dtype} {list(first.shape)} stored {STORED}"
            written = first.written()
            flagged = "" if written is None or written.all() else f"; frames flagged as written: {_runs(written)}"
            if t is None and frames > 1:
                raise ValueError(f"{where}, is a movie of {frames} frames and an array has no time axis: set "
                                 f"params.t, the 0-based frame to present (0..{frames - 1}){flagged}; bind the "
                                 "urls once per frame to crop several")
            self._t: int = 0 if t is None else t
            if not 0 <= self._t < frames:
                raise ValueError(f"params.t is {t}, and {where}, has {frames} frame(s): t is one of "
                                 f"0..{frames - 1}{flagged}")
            if channel is not None and not 0 <= channel < self._c:
                raise ValueError(f"params.channel is {channel}, and {where}, has {self._c} channel(s): channel is "
                                 f"one of 0..{self._c - 1}; {_channels(first.f)}")
            if self._depth > 1 and len(urls) > 1:
                raise ValueError(f"{where}, has {self._depth} z planes, and the urls name {len(urls)} files: "
                                 "several files are stacked along z, which a file with a z axis of its own "
                                 "already uses; bind each such file as an array of its own (one url)")
            self._check(first)
        except Exception:
            first.close()
            raise
        self._channel: int | None = channel if channel is not None else 0 if self._c == 1 else None
        self._files_on_z: bool = len(urls) > 1
        self._planes: int = len(urls) if self._files_on_z else self._depth
        self._plane: tuple[int, ...] = (() if self._channel is not None else (self._c,)) + (height, width)
        self.axes: str = ("z" if self._planes > 1 else "") + ("c" if self._channel is None else "") + "yx"
        self.shape: tuple[int, ...] = ((self._planes,) if self._planes > 1 else ()) + self._plane
        # read by range, h5py fetches the chunks a region covers (or, of a dataset stored in one piece, its
        # rows); a file that had to be staged costs the whole file whatever is read of it, and is one plane
        # when the files are the planes
        self.access: str = "chunk" if not first.staged else "plane" if self._files_on_z else "file"

    def __del__(self) -> None:      # the harness never closes arrays; the open file goes with the array
        try:
            self._last[1].close()
        except Exception:
            pass

    def _check(self, f: _File) -> None:
        """A file's frame `t` must be there and flagged as written."""
        frames = f.shape[1]
        written = f.written()
        if self._t >= frames:
            raise ValueError(f"{f.url}: the movie has {frames} frame(s) and the array is bound at params.t "
                             f"{self._t}; choose a t every file has, or bind this file apart")
        if written is not None and not written[self._t]:
            raise ValueError(f"{f.url}: frame {self._t} (params.t) of {f.ds.name!r} is flagged as not written "
                             f"(its `valid` attribute is 0 there, so the frame holds no image); frames flagged "
                             f"as written: {_runs(written)}")

    def _file(self, k: int) -> _File:
        """File k, open, its movie checked against the first file's."""
        if self._last[0] == k:
            return self._last[1]
        f = _File(self._io, self._urls[k], self._key)
        try:
            if f.shape[:1] + f.shape[2:] != self._first[:1] + self._first[2:] or f.dtype != self.dtype:
                raise ValueError(f"{f.url}: image {f.ds.name!r} is {f.dtype} {list(f.shape)} stored {STORED}, but "
                                 f"the first file {self._urls[0]} is {self.dtype} {list(self._first)}; an array "
                                 "has one shape and dtype (the number of frames may differ), so bind files that "
                                 "differ as arrays of their own (urls that leave them out, or one url per file)")
            self._check(f)
        except Exception:
            f.close()
            raise
        self._last[1].close()
        self._last = (k, f)
        return f

    def _read_plane(self, k: int, c: Index, y: Index, x: Index) -> np.ndarray:
        """Plane k of the array: file k's only z plane, or z plane k of the one file."""
        return (self._file(k).read(c, self._t, 0, y, x) if self._files_on_z
                else self._file(0).read(c, self._t, k, y, x))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        y, x = region.get("y", slice(None)), region.get("x", slice(None))
        c: Index = self._channel if self._channel is not None else region.get("c", slice(None))
        if "z" not in self.axes:
            return self._read_plane(0, c, y, x)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._read_plane(range(self._planes)[z], c, y, x)    # IndexError when out of range, like numpy
        planes = [self._read_plane(k, c, y, x) for k in range(self._planes)[z]]
        if not planes:          # an empty z range, as numpy
            inner = (y, x) if self._channel is not None else (c, y, x)
            return np.empty((0, *np.broadcast_to(np.zeros((), self.dtype), self._plane)[inner].shape), self.dtype)
        return np.stack(planes)


def _split(url: str) -> tuple[str, str | None]:
    """(container url, member or glob, or None), split where io splits: at the first '::' of the url's path."""
    path = url.find("/", url.find("://") + 3)
    i = url.find("::", path) if path >= 0 else -1
    return (url, None) if i < 0 else (url[:i], url[i + 2:])


def _folders(names: list[str]) -> str:
    """What a directory (or a zip) offers a glob, for an error: its sub-folders, and its files as
    `*.<extension>` patterns with their counts."""
    counts: dict[str, int] = {}
    for n in names:
        if n.endswith("/"):
            pattern = n if n.count("/") == 1 else n.split("/", 1)[0] + "/"
        else:
            folder, _, base = n.rpartition("/")
            pattern = (folder + "/" if folder else "") + ("*." + base.rpartition(".")[2] if "." in base else "*")
        counts[pattern] = counts.get(pattern, 0) + 1
    shown = [p if p.endswith("/") else f"{p} ({c})" for p, c in sorted(counts.items())]
    more = f", ... ({len(shown) - LISTED} more)" if len(shown) > LISTED else ""
    return ", ".join(shown[:LISTED]) + more or "nothing"


def _expand(url: str, io: IO) -> list[str]:
    """The files a url stands for (`io.expand`: a glob's matches sorted by name, any other url itself); a glob
    that matches nothing says what its directory holds."""
    try:
        return io.expand(url)
    except ValueError as e:
        container, member = _split(url)
        if member is None:
            raise
        raise ValueError(f"{e}; it holds: {_folders(io.list(container))}") from e


def open_array(src: Source, io: IO) -> Array:
    if not src.urls:
        raise ValueError("the binding names no file")
    urls = [u for url in src.urls for u in _expand(url, io)]
    if len(set(urls)) != len(urls):
        raise ValueError("the urls (after glob expansion) name the same file twice")
    return _Timepoint(io, urls, src.params)
