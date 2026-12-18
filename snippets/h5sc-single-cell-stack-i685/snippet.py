"""The single-cell image stack of scPortrait .h5sc files (AnnData HDF5), read by range with h5py: chosen image
channels as a raw, or one mask channel as a binary label, with the cell index as z.

An .h5sc file keeps every cell's crop in one float16 dataset, `obsm/single_cell_images`, stored (cell, channel,
y, x) in chunks of one channel of one cell. The channels are the segmentation masks of the cell first and its
image channels after them, and the dataset's attributes name them: `channel_names` (seg_all_nucleus,
seg_all_cytosol, Hoechst, ...) and `channel_mapping` (`mask` or `image_channel`, one per channel).

- `channels` makes the array a raw: those channels, in the order given, as (c, z, y, x), z being the cell index.
  The cells are independent crops, not planes of a volume.
- `mask` makes it a label: that one mask channel as (z, y, x) uint8, 1 where the stored value is above
  `threshold` (0.5 unless set) and 0 elsewhere. The masks are stored as floats in [0, 1] with soft edges: the
  cell's binary mask smoothed with a Gaussian of sigma 1 pixel (measured on the files this was written for, see
  README), so a pixel of the binary mask is one whose stored value is above 0.5.

Several urls, and globs over an HTTP directory index, are the cells of those files one after another along z, in
the order of the urls; the files of one array have crops of one size and the same names for the channels chosen.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "h5sc-single-cell-stack-i685"
KEY = "obsm/single_cell_images"     # where scPortrait keeps the stack (cell, channel, y, x)
MASK, IMAGE = "mask", "image_channel"   # the values of the dataset's `channel_mapping`
THRESHOLD = 0.5
LISTED = 12                         # files or names an error lists


class _File:
    """One .h5sc file: its stack and what the stack says about its channels."""

    def __init__(self, url: str, f: h5py.File, whole: bool) -> None:
        self.url, self.f, self.whole = url, f, whole
        ds = f.get(KEY)
        if not isinstance(ds, h5py.Dataset):
            raise KeyError(f"{url} has no dataset {KEY!r}, the stack of a scPortrait .h5sc file; it holds: "
                           f"{_holds(f)}")
        if ds.ndim != 4 or ds.dtype.kind not in "fiu":
            raise ValueError(f"{url}: dataset {KEY!r} is {ds.dtype} {list(ds.shape)}, not a stack of numbers "
                             "stored (cell, channel, y, x)")
        self.ds = ds
        self.cells, self.n_channels, self.y, self.x = (int(n) for n in ds.shape)
        self.names: list[str | None] = _texts(ds.attrs.get("channel_names"), self.n_channels)
        self.kinds: list[str | None] = _texts(ds.attrs.get("channel_mapping"), self.n_channels)

    def offers(self) -> str:
        """The channels as an error lists them: index, name and kind, as far as the file states them."""
        rows = []
        for i, (name, kind) in enumerate(zip(self.names, self.kinds)):
            rows.append(f"{i} {name if name is not None else '(no name)'}" + (f" ({kind})" if kind is not None else ""))
        stated = "" if any(n is not None for n in self.names) else (
            "; the dataset has no channel_names attribute, so a channel is chosen by index only")
        return (f"channels of {self.url} (index name (kind), {self.cells} cells of {self.y}x{self.x}): "
                f"{', '.join(rows)}{stated}")

    def channel(self, choice: object, param: str, kind: str) -> int:
        """The index of the channel `choice` names (a name of `channel_names`, or an index from 0), which has to
        be of `kind` where the file states kinds. Anything else is refused with the file's channels."""
        if isinstance(choice, float) and choice.is_integer():   # 2.0, as a binding that went through JSON writes it
            choice = int(choice)
        index: int | None = None
        if isinstance(choice, str):
            hits = [i for i, name in enumerate(self.names) if name == choice]
            index = hits[0] if len(hits) == 1 else None
        elif isinstance(choice, int) and not isinstance(choice, bool) and 0 <= choice < self.n_channels:
            index = choice
        if index is None:
            raise ValueError(f"params.{param}: {choice!r} is not a channel of the file (a name as the file writes "
                             f"it, or an index from 0); {self.offers()}")
        if self.kinds[index] is not None and self.kinds[index] != kind:
            use = ("it is read as a label with params.mask" if kind == IMAGE
                   else "it is read as a raw channel with params.channels")
            raise ValueError(f"params.{param}: channel {choice!r} is of kind {self.kinds[index]!r} in the file's "
                             f"channel_mapping, not {kind!r}: {use}; {self.offers()}")
        return index


class _Stack:
    def __init__(self, files: list[_File], channels: list[int], label: bool, threshold: float) -> None:
        self._files = files
        self._channels = channels                 # per file the same indexes: checked by open_array
        self._label, self._threshold = label, threshold
        self._starts: list[int] = [0]             # the first z of each file, and the end of the last
        for file in files:
            self._starts.append(self._starts[-1] + file.cells)
        y, x = files[0].y, files[0].x
        self.axes: str = "zyx" if label else "czyx"
        self.shape: tuple[int, ...] = (self._starts[-1], y, x) if label else (len(channels), self._starts[-1], y, x)
        self.dtype: np.dtype = np.dtype(np.uint8) if label else np.dtype(files[0].ds.dtype)
        self.voxel_size_nm: dict[str, float] | None = None     # an .h5sc file states no pixel size
        # a chunk is one channel of one cell, whole in y and x
        self.access: str = "file" if all(file.whole for file in files) else "chunk"

    def __del__(self) -> None:      # the harness never closes arrays; the file handles go with the array
        for file in getattr(self, "_files", []):
            try:
                file.f.close()
            except Exception:
                pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        size = dict(zip(self.axes, self.shape))
        picked: dict[str, range] = {}       # per axis the indexes asked for, an int as a run of one
        for a in "czyx":
            n = size.get(a, 1)              # a label has no c: its one mask channel
            sel = region.get(a, slice(None))
            picked[a] = range(n)[sel] if isinstance(sel, slice) else range(n)[range(n)[sel]:][:1]
        # h5py reads forwards: a run asked for backwards is read rising and turned round
        cells, rows, cols = (r if r.step > 0 else r[::-1] for r in (picked["z"], picked["y"], picked["x"]))
        out = np.zeros((len(picked["c"]), len(cells), len(rows), len(cols)), dtype=self.dtype)
        if out.size:
            self._fill(out, picked["c"], cells, slice(rows[0], rows[-1] + 1, rows.step),
                       slice(cols[0], cols[-1] + 1, cols.step))
        turned = tuple(slice(None, None, -1 if picked[a].step < 0 else 1) for a in "zyx")
        out = out[(slice(None),) + turned]
        if self._label:
            out = out[0]
        index = tuple(0 if not isinstance(region.get(a, slice(None)), slice) else slice(None) for a in self.axes)
        return np.array(out[index], order="C")

    def _fill(self, out: np.ndarray, channels: range, cells: range, rows: slice, cols: slice) -> None:
        """`out` (c, z, y, x) from the cells `cells`, a rising run over the files one after another."""
        for k, file in enumerate(self._files):
            first, end = self._starts[k], self._starts[k + 1]
            mine = _within(cells, first, end)
            if len(mine) == 0:
                continue
            along = slice(mine[0] - first, mine[-1] - first + 1, cells.step)
            at = (mine[0] - cells.start) // cells.step
            for j, c in enumerate(channels):
                stored = file.ds[along, self._channels[c], rows, cols]
                out[j, at:at + len(mine)] = (stored > self._threshold) if self._label else stored


def _within(cells: range, first: int, end: int) -> range:
    """The members of the rising range `cells` that lie in [first, end)."""
    step = cells.step
    lo = max(cells.start, first + (cells.start - first) % step)
    return range(lo, min(cells.stop, end), step)


def _forwards(r: range) -> tuple[slice, bool]:
    """A run of indexes as the slice h5py reads it (a positive step), and whether it was asked for backwards."""
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


def _texts(value: object, n: int) -> list[str | None]:
    """An attribute of n strings (bytes or str, as h5py hands them), or n times None when it is absent or is
    something else."""
    if value is None:
        return [None] * n
    items = list(np.ravel(value))
    if len(items) != n:
        return [None] * n
    out: list[str | None] = []
    for item in items:
        if isinstance(item, bytes):
            out.append(item.decode("utf-8", "replace"))
        elif isinstance(item, str):
            out.append(item)
        else:
            return [None] * n
    return out


def _holds(f: h5py.File) -> str:
    """The names at the file's root, and those under obsm, for the error of a file that has no stack."""
    names = []
    for name in list(f.keys())[:LISTED]:
        item = f.get(name)
        inner = f" ({', '.join(list(item.keys())[:LISTED])})" if name == "obsm" and isinstance(item, h5py.Group) else ""
        names.append(f"{name}{inner}")
    return ", ".join(names) or "nothing"


def _hdf5(url: str, io: IO) -> tuple[h5py.File, bool]:
    """The file opened by h5py over range reads (whole only where the host serves no ranges), and whether it was
    fetched whole. One that h5py refuses is reported with its url."""
    try:
        try:
            fh: BinaryIO = io.open(url)
            return h5py.File(fh, "r"), False
        except NeedsFetch:
            path: Path = io.fetch(url)
            return h5py.File(path, "r", locking=False), True
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


def _threshold(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1:
        raise ValueError(f"params.threshold {value!r} is not a number from 0 up to, not including, 1: a mask "
                         f"pixel is 1 where its stored value (a float in [0, 1]) is above it; {THRESHOLD} is used "
                         "when it is left out")
    return float(value)


def _same(files: list[_File], what: str, of: dict[str, list[_File]], advice: str) -> None:
    """Refuse files that differ in something one array needs them to share, naming each group."""
    if len(of) > 1:
        groups = "; ".join(f"{key}: {len(group)} file(s), e.g. {group[0].url}" for key, group in list(of.items())[:LISTED])
        raise ValueError(f"the {len(files)} files of this array differ in {what} ({groups}). {advice}")


def open_array(src: Source, io: IO) -> Array:
    params = src.params
    channels, mask = params.get("channels"), params.get("mask")
    urls: list[str] = []
    for url in src.urls:
        urls += [u for u in io.expand(url) if u not in urls]     # a glob that matches nothing is io's error
    if not urls:
        raise ValueError(f"{NAME} needs at least one url: an .h5sc file, or a glob '<dir url>/::*.h5sc'")
    files: list[_File] = []
    for url in urls:
        f, whole = _hdf5(url, io)
        files.append(_File(url, f, whole))
    first = files[0]
    if (channels is None) == (mask is None):
        raise ValueError("set exactly one of params.channels (a raw: a list of the image channels to read, by "
                         "name or index) and params.mask (a label: the one mask channel to read, by name or "
                         f"index); {first.offers()}")
    if mask is None and "threshold" in params:
        raise ValueError("params.threshold goes with params.mask only: image channels are handed on as stored")
    if mask is not None:
        if isinstance(mask, (list, tuple)):
            raise ValueError(f"params.mask {mask!r} is a list: a label is one mask channel, by name or index; bind "
                             f"each mask as its own label; {first.offers()}")
        choices, kind, param = [mask], MASK, "mask"
    else:
        if not isinstance(channels, (list, tuple)) or not channels:
            raise ValueError(f"params.channels {channels!r} is not a list of channels, by name or index, e.g. "
                             f"[2, 3, 4]; {first.offers()}")
        choices, kind, param = list(channels), IMAGE, "channels"
    indexes = [first.channel(choice, param, kind) for choice in choices]
    if len(set(indexes)) != len(indexes):
        raise ValueError(f"params.channels {channels!r} names a channel twice; {first.offers()}")
    sizes: dict[str, list[_File]] = {}
    named: dict[str, list[_File]] = {}
    for file in files:
        mine = [file.channel(choice, param, kind) for choice in choices]
        sizes.setdefault(f"{file.y}x{file.x} crops", []).append(file)
        key = f"{param} {choices!r} are " + ", ".join(f"{i} {file.names[i]}" for i in mine)
        named.setdefault(key, []).append(file)
    _same(files, "crop size", sizes, "One array has one size in y and x: bind each group as its own array (its "
                                     "own urls or glob), with its own labels")
    _same(files, "the channels chosen", named, "One array has the same channels in every file: bind each group as "
                                               "its own array, or choose channels that every file names alike")
    return _Stack(files, indexes, mask is not None, _threshold(params.get("threshold", THRESHOLD)))
