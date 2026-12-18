"""The annotators' choice among the candidate masks of an HDF5 crop set, as one label plane per crop.

A split file of Zenodo 15480470 (STED images of synaptic proteins, annotated on Zooniverse) holds its image
crops as `crops`, stored [N, 80, 80], and for every crop a stack of candidate masks, `masks`, stored
[N, 8, 80, 80]. Which candidates the annotators chose is not in `masks`: it is in the JSON text attribute
`metadata` of `crops`, a list with one object per crop, where `seg_votes` lists the votes (each the number of a
candidate) and `seg_majority` the candidate with the most votes. This snippet reads that attribute and presents
`masks` as the label it stands for:

- on the grid of the crops, zyx [N, 80, 80]: plane i is the chosen mask of crop i (`choice: majority`, the
  `seg_majority` plane; `choice: votes`, the mean of the voted planes, kept where it reaches `threshold`);
- or, with `image`, on the grid of one of the file's original images, zyx [channels, Y, X]: every crop cut from
  that image has its chosen mask pasted where the crop was cut (`id_coord`, `channel`), as the deposit's loader
  builds its training target.

A vote that names no stored plane (8 and -1 here) is not counted, and a crop without a counted vote is an empty
plane. The label holds 1 where the mask is set, or with `ids: class` the crop's shape class (`class_majority`)
plus 1. Only the voted planes of the crops under a region are read. See README.md.
"""
import json
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-crop-voted-masks-i959"
ATTR = "metadata"               # the attribute of the crop dataset that holds one JSON object per crop
VOTES, MAJORITY, CLASS = "seg_votes", "seg_majority", "class_majority"
IMAGE, CHANNEL, CENTRE = "img_name", "channel", "id_coord"
CHOICES = ("majority", "votes")
IDS = ("binary", "class")
LISTED = 40                     # names or values in an error before it is cut
MAX_ID = 255                    # the label is uint8


class _Plan:
    """What the metadata says of every crop, as arrays over the crop number."""

    def __init__(self, weights: np.ndarray, ids: np.ndarray) -> None:
        self.weights = weights                      # [N, K]: the votes counted for each candidate plane
        self.total = weights.sum(axis=1)            # [N]: the counted votes; 0 = an empty plane
        self.ids = ids                              # [N] uint8: the id the crop's mask is painted with

    def chosen(self, masks: h5py.Dataset, i: int, y: slice, x: slice, threshold: float) -> np.ndarray | None:
        """The chosen mask of crop i within rows y and columns x of the crop, as booleans; None when the crop
        has no counted vote. Only the planes that were voted for are read."""
        if not self.total[i]:
            return None
        planes = [int(k) for k in np.flatnonzero(self.weights[i])]
        block = np.asarray(masks[i, planes, y, x]) != 0             # [voted planes, rows, columns]
        votes = np.tensordot(self.weights[i, planes], block, axes=1)
        return votes >= threshold * float(self.total[i])


class _Crops:
    """zyx [N, height, width]: plane i is the chosen mask of crop i."""

    def __init__(self, f: h5py.File, masks: h5py.Dataset, plan: _Plan, threshold: float, access: str) -> None:
        self._f, self._masks, self._plan, self._threshold = f, masks, plan, threshold
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = (int(masks.shape[0]), int(masks.shape[2]), int(masks.shape[3]))
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = access

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        _close(self._f)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zs, ys, xs), drop = _picked(region, self.axes, self.shape)
        (y, rows), (x, cols) = _span(ys), _span(xs)
        out = np.zeros((len(zs), len(ys), len(xs)), dtype=self.dtype)
        if out.size:
            for j, i in enumerate(zs):
                mask = self._plan.chosen(self._masks, i, y, x, self._threshold)
                if mask is not None:
                    out[j] = mask[np.ix_(rows, cols)] * self._plan.ids[i]
        return np.ascontiguousarray(out[drop])


class _Pasted:
    """zyx [channels, Y, X] of one original image: the chosen mask of every crop cut from it, where it was cut."""

    def __init__(self, f: h5py.File, masks: h5py.Dataset, plan: _Plan, threshold: float, access: str,
                 shape: tuple[int, int, int], crops: np.ndarray, channel: np.ndarray, top: np.ndarray,
                 left: np.ndarray) -> None:
        self._f, self._masks, self._plan, self._threshold = f, masks, plan, threshold
        self._crops, self._channel, self._top, self._left = crops, channel, top, left   # per crop of this image
        self._side = (int(masks.shape[2]), int(masks.shape[3]))
        self.axes: str = "zyx"
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = np.dtype(np.uint8)
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = access

    def __del__(self) -> None:
        _close(self._f)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        (zs, ys, xs), drop = _picked(region, self.axes, self.shape)
        (y, rows), (x, cols) = _span(ys), _span(xs)
        out = np.zeros((len(zs), len(ys), len(xs)), dtype=self.dtype)
        if out.size:
            height, width = self._side
            under = ((self._top < y.stop) & (self._top + height > y.start)
                     & (self._left < x.stop) & (self._left + width > x.start))
            for j, c in enumerate(zs):
                canvas = np.zeros((y.stop - y.start, x.stop - x.start), dtype=self.dtype)
                for n in np.flatnonzero(under & (self._channel == c)):      # in the file's order of crops
                    top, left = int(self._top[n]), int(self._left[n])
                    y0, y1 = max(y.start, top), min(y.stop, top + height)   # the crop's part under the region,
                    x0, x1 = max(x.start, left), min(x.stop, left + width)  # in the image's rows and columns
                    i = int(self._crops[n])
                    mask = self._plan.chosen(self._masks, i, slice(y0 - top, y1 - top), slice(x0 - left, x1 - left),
                                             self._threshold)
                    if mask is not None:
                        box = canvas[y0 - y.start:y1 - y.start, x0 - x.start:x1 - x.start]
                        box[mask] = self._plan.ids[i]       # where two crops overlap, the later one's id stays
                out[j] = canvas[np.ix_(rows, cols)]
        return np.ascontiguousarray(out[drop])


def _close(f: h5py.File) -> None:
    try:
        f.close()
    except Exception:
        pass


def _picked(region: dict[str, int | slice], axes: str,
            shape: tuple[int, ...]) -> tuple[list[range], tuple[int | slice, ...]]:
    """The indexes a region selects along every axis, as numpy would (an int as a range of one), and the index
    that drops the axes an int selected from a block that kept them all."""
    unknown = sorted(set(region) - set(axes))
    if unknown:
        raise KeyError(f"region names {unknown}, and the array's axes are {axes!r}")
    picked: list[range] = []
    drop: list[int | slice] = []
    for a, n in zip(axes, shape):
        sel = region.get(a, slice(None))
        if isinstance(sel, slice):
            picked.append(range(n)[sel])
            drop.append(slice(None))
        else:
            i = range(n)[sel]                       # IndexError when out of range, like numpy
            picked.append(range(i, i + 1))
            drop.append(0)
    return picked, tuple(drop)


def _span(r: range) -> tuple[slice, np.ndarray]:
    """The run of rows (or columns) that holds every index of `r`, and where each index lies in that run."""
    if len(r) == 0:
        return slice(0, 0), np.zeros(0, dtype=np.intp)
    lo, hi = min(r[0], r[-1]), max(r[0], r[-1])
    return slice(lo, hi + 1), np.arange(r.start, r.stop, r.step, dtype=np.intp) - lo


def _whole(value: object) -> int | None:
    """A whole number as an int (3.0 is one, through JSON; true is not); None otherwise."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _cut(rows: list[str]) -> str:
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"{', '.join(rows[:LISTED]) or 'none'}{more}"


def _counted(values: list[object]) -> str:
    """Distinct values with the number of times each is met, e.g. '-1 (x156), 0 (x1568)'."""
    counts: dict[str, int] = {}
    for v in values:
        name = repr(v) if _whole(v) is None else str(_whole(v))
        counts[name] = counts.get(name, 0) + 1

    def order(name: str) -> tuple[int, int, str]:
        try:
            return 0, int(name), ""
        except ValueError:
            return 1, 0, name

    return _cut([f"{name} (x{counts[name]})" for name in sorted(counts, key=order)])


def _what(node: h5py.Group | h5py.Dataset | None) -> str:
    if isinstance(node, h5py.Dataset):
        return f"{node.dtype} {[int(n) for n in node.shape]}"
    return "a group" if isinstance(node, h5py.Group) else "not a dataset or a group"


def _members(f: h5py.File) -> str:
    """The file's root members and those of its groups, one level down: every dataset a param can name."""
    rows: list[str] = []
    for name in sorted(f.keys()):
        node = f.get(name)
        if isinstance(node, h5py.Group):
            rows += [f"{name}/{m} ({_what(node.get(m))})" for m in sorted(node.keys())] or [f"{name} (an empty group)"]
        else:
            has = isinstance(node, h5py.Dataset) and len(node.attrs)
            rows.append(f"{name} ({_what(node)}{f', attributes {sorted(node.attrs.keys())}' if has else ''})")
    return f"the file holds (dtype, stored shape): {_cut(rows)}"


def _dataset(f: h5py.File, name: object, param: str, role: str) -> h5py.Dataset:
    if not isinstance(name, str) or not name.strip("/"):
        raise ValueError(f"params.{param} is needed, the HDF5 path of {role} (got {name!r}); {_members(f)}")
    ds = f.get(name)
    if not isinstance(ds, h5py.Dataset):
        raise KeyError(f"params.{param}: no dataset {name!r} in the file; {_members(f)}. params.{param} is {role}")
    if ds.dtype.kind not in "biu":
        raise ValueError(f"params.{param}: dataset {name!r} is {ds.dtype}, not an array of whole numbers; "
                         f"{_members(f)}")
    return ds


def _metadata(f: h5py.File, patches: h5py.Dataset, name: str, count: int) -> list[dict]:
    """The crops' metadata: the JSON list in the attribute `metadata` of the crop dataset, one object per crop."""
    if ATTR not in patches.attrs:
        raise ValueError(f"params.patches {name!r} has no attribute {ATTR!r} (its attributes: "
                         f"{sorted(patches.attrs.keys())}): the votes are read from that attribute of the crop "
                         f"dataset, a JSON list with one object per crop; {_members(f)}")
    text = patches.attrs[ATTR]
    if isinstance(text, np.ndarray) and text.size == 1:
        text = text.reshape(-1)[0]
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    try:
        entries = json.loads(text) if isinstance(text, str) else None
    except ValueError as e:
        raise ValueError(f"attribute {ATTR!r} of {name!r} is not JSON: {e}") from e
    if (not isinstance(entries, list) or len(entries) != count
            or not all(isinstance(e, dict) for e in entries)):
        found = f"a list of {len(entries)}" if isinstance(entries, list) else type(entries).__name__
        raise ValueError(f"attribute {ATTR!r} of {name!r} is {found}, not a JSON list with one object for each of "
                         f"the {count} crops")
    return entries


def _offers(entries: list[dict], planes: int) -> str:
    """What the metadata holds, as an error names it: its keys, the vote values and the majorities."""
    keys: dict[str, int] = {}
    for e in entries:
        for k in e:
            keys[k] = keys.get(k, 0) + 1
    everywhere = sorted(k for k, n in keys.items() if n == len(entries))
    partly = sorted(f"{k} (on {n} crops)" for k, n in keys.items() if n != len(entries))
    votes = [v for e in entries if isinstance(e.get(VOTES), list) for v in e[VOTES]]
    text = (f"the metadata of the {len(entries)} crops has the keys {everywhere}"
            f"{f' and, not on every crop, {partly}' if partly else ''}; {VOTES} holds {len(votes)} votes with the "
            f"values {_counted(votes)}; {MAJORITY} is {_counted([e.get(MAJORITY) for e in entries])}; the candidate "
            f"planes are 0..{planes - 1}, so a vote for another number names no stored plane and is not counted")
    if any(CLASS in e for e in entries):
        text += f"; {CLASS} is {_counted([e.get(CLASS) for e in entries])}"
    return text


def _plan(entries: list[dict], planes: int, choice: object, ids: object, classes: object, offers: str) -> _Plan:
    """The votes counted for every candidate plane of every crop, and the id each crop is painted with."""
    if choice not in CHOICES:
        raise ValueError(f"params.choice is needed, how a crop's mask is chosen among its {planes} candidate planes "
                         f"(got {choice!r}): 'majority', the plane {MAJORITY} names, or 'votes', the mean of the "
                         f"planes {VOTES} names (a plane as often as it was voted for), kept where it reaches "
                         f"params.threshold; {offers}")
    key = MAJORITY if choice == "majority" else VOTES
    weights = np.zeros((len(entries), planes), dtype=np.int64)
    for i, e in enumerate(entries):
        named = e.get(key)
        named = named if choice == "votes" else [named]
        if not isinstance(named, list) or any(_whole(v) is None for v in named):
            raise ValueError(f"crop {i}: {key} is {str(e.get(key))[:80]!r} (keys of this crop: {sorted(e)}), not "
                             f"{'a list of whole numbers' if choice == 'votes' else 'a whole number'}; params.choice "
                             f"{choice!r} reads it for every crop; {offers}")
        for v in named:
            if 0 <= _whole(v) < planes:
                weights[i, _whole(v)] += 1
    if ids not in IDS:
        raise ValueError(f"params.ids {ids!r} is not one of {list(IDS)}: 'binary' (the default) paints a chosen mask "
                         f"with 1, 'class' with the crop's {CLASS} + 1; {offers}")
    if ids == "binary":
        if classes is not None:
            raise ValueError(f"params.classes {classes!r} goes with ids: class; ids is 'binary' here")
        return _Plan(weights, np.ones(len(entries), dtype=np.uint8))
    numbers = [_whole(e.get(CLASS)) for e in entries]
    if any(v is None or not 0 <= v < MAX_ID for v in numbers):
        raise ValueError(f"params.ids 'class' paints a crop with its {CLASS} + 1, and {CLASS} is not a whole number "
                         f"0..{MAX_ID - 1} on every crop; {offers}")
    present = sorted(set(numbers))
    listed = classes if isinstance(classes, (list, tuple)) else [classes]
    named = [_whole(v) for v in listed]
    if classes is None or None in named or len(set(named)) != len(named) or sorted(named) != present:
        raise ValueError(f"params.classes {classes!r} is not the class numbers the crops have: with ids: class it is "
                         f"needed and names exactly the values of {CLASS}, each once, {present} here ({CLASS}: "
                         f"{_counted(numbers)}); class n is painted as id n + 1. The file names no class, so the "
                         f"binding states the numbers its class names stand on; {offers}")
    return _Plan(weights, (np.asarray(numbers) + 1).astype(np.uint8))


def _threshold(value: object, choice: str) -> float:
    if value is None:
        return 0.5
    if choice != "votes":
        raise ValueError(f"params.threshold {value!r} goes with choice: votes; choice: majority is one plane, taken "
                         "as it is stored")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
        raise ValueError(f"params.threshold {value!r} is not a number above 0 and up to 1: the share of a crop's "
                         "counted votes whose planes must be set at a pixel for the pixel to be in the mask "
                         "(default 0.5; 1 keeps the pixels every voted plane has)")
    return float(value)


def _pasted(f: h5py.File, masks: h5py.Dataset, plan: _Plan, threshold: float, access: str, entries: list[dict],
            image: object, offers: str) -> _Pasted:
    """The label on the grid of the original image `image`: where each of its crops was cut."""
    names = [e.get(IMAGE) for e in entries]
    cut = f"{IMAGE} of the crops is {_counted(names)}"
    if not isinstance(image, str) or not image.strip("/"):
        raise ValueError(f"params.image {image!r} is not the HDF5 path of an original image; {cut}; {_members(f)}")
    ds = f.get(image)
    name = image.strip("/").split("/")[-1]
    if not isinstance(ds, h5py.Dataset) or ds.ndim != 3:
        raise KeyError(f"params.image {image!r} is not a dataset stored as [channels, Y, X] in the file; {cut}; "
                       f"{_members(f)}")
    mine = [i for i, n in enumerate(names) if n == name]
    if not mine:
        raise ValueError(f"params.image {image!r}: no crop has {IMAGE} {name!r}; {cut}; {_members(f)}")
    channels, height, width = (int(n) for n in ds.shape)
    side = (int(masks.shape[2]), int(masks.shape[3]))
    channel: list[int] = []
    top: list[int] = []
    left: list[int] = []
    for i in mine:
        c, at = _whole(entries[i].get(CHANNEL)), entries[i].get(CENTRE)
        centre = [_whole(v) for v in at] if isinstance(at, list) and len(at) == 2 else [None]
        if c is None or not 0 <= c < channels or None in centre:
            raise ValueError(f"crop {i}: {CHANNEL} {str(entries[i].get(CHANNEL))[:40]!r} and {CENTRE} {str(at)[:40]!r} "
                             f"are not a channel 0..{channels - 1} and a [y, x] of whole numbers: the crop cannot "
                             f"be placed on {image!r}, stored as {[channels, height, width]}; {offers}")
        channel.append(c)
        top.append(centre[0] - side[0] // 2)        # the crop is rows y - 40 .. y + 39 of the image for a side of 80
        left.append(centre[1] - side[1] // 2)
    return _Pasted(f, masks, plan, threshold, access, (channels, height, width), np.asarray(mine), np.asarray(channel),
                   np.asarray(top), np.asarray(left))


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    """The file opened by h5py; one it refuses (not HDF5, or cut short) is reported with its url."""
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open: {e}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one HDF5 file, the one that holds the crops, their candidate masks and the "
                         f"votes, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f, fetched = _hdf5(fh, url), False
    except NeedsFetch:      # deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f, fetched = _hdf5(path, url), True
    try:
        params = src.params
        masks = _dataset(f, params.get("key"), "key", "the candidate masks, stored [crops, candidates, y, x]")
        patches = _dataset(f, params.get("patches"), "patches",
                           f"the crops the masks annotate, stored [crops, y, x], whose attribute {ATTR!r} holds the "
                           "votes")
        stored, grid = [int(n) for n in masks.shape], [int(n) for n in patches.shape]
        if masks.ndim != 4 or patches.ndim != 3 or grid != [stored[0], *stored[2:]]:
            raise ValueError(f"params.key {params.get('key')!r} is stored as {stored} and params.patches "
                             f"{params.get('patches')!r} as {grid}: the masks are [crops, candidates, y, x] and the "
                             f"crops [crops, y, x] of the same crops, y and x; {_members(f)}")
        entries = _metadata(f, patches, str(params.get("patches")), stored[0])
        offers = _offers(entries, stored[1])
        choice = params.get("choice")
        plan = _plan(entries, stored[1], choice, params.get("ids", "binary"), params.get("classes"), offers)
        threshold = _threshold(params.get("threshold"), str(choice))
        access = "file" if fetched else ("chunk" if masks.chunks else "plane")
        if params.get("image") is None:
            return _Crops(f, masks, plan, threshold, access)
        return _pasted(f, masks, plan, threshold, access, entries, params.get("image"), offers)
    except Exception:
        f.close()
        raise
