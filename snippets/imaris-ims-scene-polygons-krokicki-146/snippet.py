"""One array of an Imaris file (.ims, HDF5), from a zip member or a plain URL: an image channel, or the polygons
of one folder of the file's Surpass scene drawn as instance ids on the image's grid.

An Imaris file keeps its image under DataSet/ResolutionLevel <r>/TimePoint <t>/Channel <c>/Data, stored zyx and
padded to whole chunks, and says what the image is in the attributes of DataSetInfo/Image (each written as an
array of single characters): X, Y, Z, the size in voxels; ExtMin0..2 and ExtMax0..2, the outer corners of the
volume along x, y, z in `Unit`. The scene is XML text in the dataset Scene8/Data (Scene/Data in older files):
folders (bpComponentGroup) of Measurement Points objects (bpMeasurementPoints), each a list of
<Point Position="x y z" TimeIndex="t"/> in the same unit, joined in file order when its LineMode is Polygon.

- `channel`: the image. ResolutionLevel 0 of that channel, cut to Z, Y, X of DataSetInfo/Image (the padding is
  never returned), in the dataset's dtype.
- `folder`: a label. Every Measurement Points object of that scene folder is one id, 1 for the first object of
  the folder, 2 for the second, ... A point lies in voxel floor((position - ExtMin) / voxel size), voxel size =
  (ExtMax - ExtMin) / (X, Y, Z), x the column, y the row, z the plane; the id is written to the voxel of every
  point and to every voxel the straight line between consecutive points passes through, and with `close` to
  those of the line from the last point back to the first. Every other voxel is 0.

Both report the voxel size (ExtMax - ExtMin) / size, in nm by `Unit`. A param that is missing or does not fit
the file raises an error that lists the file's channels and its scene folders with their objects.
"""
import math
import xml.etree.ElementTree as ET
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imaris-ims-scene-polygons-krokicki-146"
LEVEL = "DataSet/ResolutionLevel 0"             # the full-resolution image; the other levels are its pyramid
IMAGE = "DataSetInfo/Image"
SCENES = ("Scene8/Data", "Scene/Data")          # the scene as UTF-8 text, and as older versions wrote it
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "micron": 1e3, "mm": 1e6, "m": 1e9}    # DataSetInfo/Image Unit -> nm
POLYGON = "Polygon"                             # the LineMode that joins an object's points in file order
SHOWN = 12                                      # objects of one folder, and folders, named in an error at most
Index = int | slice
Objects = list[tuple[str, str, str, np.ndarray, np.ndarray]]    # (folder, name, LineMode, positions (n, 3), TimeIndex)


def _text(obj: h5py.Group | h5py.Dataset | None, name: str) -> str | None:
    """An attribute as text, or None when the object does not have it. Imaris writes every attribute, numbers
    included, as an array of single characters."""
    if obj is None or name not in obj.attrs:
        return None
    value = obj.attrs[name]
    if isinstance(value, np.ndarray) and value.dtype.kind == "S":
        value = b"".join(value.ravel().tolist())
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, np.ndarray):
        value = " ".join(str(v) for v in value.ravel().tolist())
    return str(value).strip("\0 \t\r\n")


def _number(text: str | None) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text) if text is not None else math.nan
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _numbered(group: h5py.Group | None, word: str) -> list[int]:
    """The N of the members `<word> N` of a group that are groups, sorted."""
    found: list[int] = []
    for key in group.keys() if group is not None else ():
        head, _, n = key.rpartition(" ")
        if head == word and n.isdigit() and isinstance(group.get(key), h5py.Group):
            found.append(int(n))
    return sorted(found)


class _Grid:
    """The image as DataSetInfo/Image states it: its size in voxels and where it lies in the file's unit."""

    def __init__(self, f: h5py.File, url: str) -> None:
        info = f.get(IMAGE)
        if not isinstance(info, h5py.Group):
            raise ValueError(f"{url}: no group {IMAGE} in the file, so not an Imaris file (.ims); its root holds "
                             f"{sorted(f.keys())[:SHOWN]}")
        size = [_number(_text(info, k)) for k in "XYZ"]
        low = [_number(_text(info, f"ExtMin{k}")) for k in range(3)]
        high = [_number(_text(info, f"ExtMax{k}")) for k in range(3)]
        if (None in size + low + high or any(n != int(n) or n < 1 for n in size)
                or any(b <= a for a, b in zip(low, high))):
            raise ValueError(f"{url}: {IMAGE} does not give an image: X, Y, Z (whole numbers from 1) are "
                             f"{[_text(info, k) for k in 'XYZ']}, ExtMin0..2 {[_text(info, f'ExtMin{k}') for k in range(3)]}"
                             f" and ExtMax0..2 {[_text(info, f'ExtMax{k}') for k in range(3)]} (numbers, each ExtMax "
                             "above its ExtMin)")
        self.size = np.array(size, np.int64)                                # voxels along x, y, z
        self.low = np.array(low, np.float64)                                # ExtMin: the outer corner of voxel 0
        self.high = np.array(high, np.float64)
        self.step = (self.high - self.low) / self.size                      # one voxel, in the file's unit
        self.shape: tuple[int, int, int] = (int(size[2]), int(size[1]), int(size[0]))   # z, y, x
        self.unit: str = _text(info, "Unit") or ""
        to_nm = UNIT_NM.get(self.unit.lower())
        self.voxel_size_nm: dict[str, float] | None = None if to_nm is None else {
            a: float(self.step[k] * to_nm) for a, k in (("z", 2), ("y", 1), ("x", 0))}


def _timepoints(f: h5py.File) -> list[int]:
    return _numbered(f.get(LEVEL), "TimePoint")


def _channels(f: h5py.File, t: int) -> list[tuple[int, str]]:
    """(number, name) of the channels of a time point, the name from DataSetInfo/Channel <n>."""
    return [(c, _text(f.get(f"DataSetInfo/Channel {c}"), "Name") or "")
            for c in _numbered(f.get(f"{LEVEL}/TimePoint {t}"), "Channel")]


def _scene(f: h5py.File, url: str) -> Objects | None:
    """The Measurement Points objects of the file's scene, in file order, each with the folder it is in; None
    for a file without a scene."""
    ds = next((f[k] for k in SCENES if isinstance(f.get(k), h5py.Dataset)), None)
    if ds is None:
        return None
    stored = ds[()]
    if isinstance(stored, np.ndarray) and stored.dtype.kind == "O":    # variable-length pieces of one text
        pieces = [p.tobytes() if isinstance(p, np.ndarray) else p.encode() if isinstance(p, str) else bytes(p)
                  for p in stored.ravel().tolist()]
        data = b"".join(pieces)
    else:
        data = stored.encode() if isinstance(stored, str) else np.asarray(stored).tobytes()
    data = data.rstrip(b"\0")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"{url}: {ds.name} is XML with a DOCTYPE or entity declaration, which is refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"{url}: {ds.name} ({len(data)} bytes, starting {data[:60]!r}) is not the XML of an "
                         f"Imaris scene: {e}") from None
    found: Objects = []

    def walk(element: ET.Element, folder: str) -> None:
        for child in element:
            if child.tag == "bpComponentGroup":         # a folder; its members are inside its bpSurfaceComponent
                walk(child, (child.findtext("bpSurfaceComponent/name") or "").strip())
            elif child.tag == "bpMeasurementPoints":
                name = (child.findtext("bpSurfaceComponent/name") or "").strip()
                at, times = [], []
                for n, point in enumerate(child.iter("Point"), 1):
                    words = (point.get("Position") or "").split()
                    xyz = [_number(w) for w in words]
                    t = point.get("TimeIndex", "0").strip()
                    if len(xyz) != 3 or None in xyz or not t.lstrip("-").isdigit():
                        raise ValueError(f"{url}: point {n} of object {name!r} in scene folder {folder!r} has "
                                         f"Position {point.get('Position')!r} and TimeIndex {point.get('TimeIndex')!r}"
                                         ", not three numbers x y z and a whole number")
                    at.append(xyz)
                    times.append(int(t))
                found.append((folder, name, (child.findtext("LineMode") or "").strip(),
                              np.array(at, np.float64).reshape(-1, 3), np.array(times, np.int64)))
            else:
                walk(child, folder)

    walk(root, "")
    return found


def _offers(f: h5py.File, url: str, objects: Objects | None, times: list[int], t: int | None) -> str:
    """What a binding can choose in this file: its channels, and the folders of its scene with their objects."""
    channels = _channels(f, t if t in times else times[0]) if times else []
    said = [f"image channels (`channel`): {', '.join(f'{c} {n!r}' for c, n in channels) or 'none'}"]
    if len(times) != 1:
        said.append(f"time points (`timepoint`): {times}")
    if objects is None:
        said.append(f"no scene ({' or '.join(SCENES)}), so no `folder`")
    else:
        folders: dict[str, list[str]] = {}
        for folder, name, _, at, _ in objects:
            folders.setdefault(folder, []).append(f"{name!r} ({len(at)})")
        rows = [f"{folder!r} with {len(names)} object(s): {', '.join(names[:SHOWN])}"
                + (", ..." if len(names) > SHOWN else "") for folder, names in list(folders.items())[:SHOWN]]
        said.append("scene folders of Measurement Points objects (`folder`; each object with its number of points): "
                    + ("; ".join(rows) or "none") + (f"; ... ({len(folders)} folders)" if len(folders) > SHOWN else ""))
    return f"{url} offers " + ". ".join(said)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _index(sel: Index, n: int) -> tuple[Index, bool]:
    """One axis selection as h5py takes it (a non-negative int, or a slice with a positive step), and whether
    what it reads comes out in the opposite order to the one asked for."""
    if not isinstance(sel, slice):
        return range(n)[sel], False             # IndexError when out of range, like numpy
    r = range(n)[sel]
    if len(r) == 0:
        return slice(0, 0), False
    if r.step > 0:
        return slice(r[0], r[-1] + 1, r.step), False
    return slice(r[-1], r[0] + 1, -r.step), True


class _Channel:
    """One channel of the image at full resolution, without the padding Imaris stores around it."""
    axes: str = "zyx"

    def __init__(self, f: h5py.File, ds: h5py.Dataset, grid: _Grid, access: str) -> None:
        self._f, self._ds = f, ds
        self.shape: tuple[int, ...] = grid.shape
        self.dtype: np.dtype = np.dtype(ds.dtype)
        self.voxel_size_nm: dict[str, float] | None = grid.voxel_size_nm
        self.access: str = access if access == "file" else ("chunk" if ds.chunks else "plane")

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, Index]) -> np.ndarray:
        index, undo = [], []
        for axis, n in zip(self.axes, self.shape):      # n is the image's size: the padding is out of reach
            sel, backwards = _index(region.get(axis, slice(None)), n)
            index.append(sel)
            if isinstance(sel, slice):
                undo.append(slice(None, None, -1) if backwards else slice(None))
        return np.array(np.asarray(self._ds[tuple(index)])[tuple(undo)], order="C")


def _clipped(a: np.ndarray, b: np.ndarray, size: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The parts of the segments a[k] -> b[k] that lie in the box from 0 to `size`; a segment with no part in
    it is left out."""
    d = b - a
    enter, leave = np.zeros(len(a)), np.ones(len(a))
    with np.errstate(divide="ignore", invalid="ignore"):
        for k in range(3):
            still = d[:, k] == 0                        # runs along this axis: inside its two faces, or never
            t0, t1 = (0 - a[:, k]) / d[:, k], (size[k] - a[:, k]) / d[:, k]
            outside = (a[:, k] < 0) | (a[:, k] > size[k])
            enter = np.maximum(enter, np.where(still, np.where(outside, np.inf, -np.inf), np.minimum(t0, t1)))
            leave = np.minimum(leave, np.where(still, np.inf, np.maximum(t0, t1)))
    keep = enter <= leave
    return a[keep] + enter[keep, None] * d[keep], a[keep] + leave[keep, None] * d[keep]


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The voxels that the straight segments a[k] -> b[k] pass through (positions in voxel units, voxel i spanning
    [i, i + 1)), as (segment index, voxel (m, 3)). A segment is cut where it crosses a voxel face, and each piece
    lies in the voxel of its midpoint."""
    lo = np.floor(np.minimum(a, b)).astype(np.int64)
    hi = np.floor(np.maximum(a, b)).astype(np.int64)
    every = np.arange(len(a))
    segment, t = [every, every], [np.zeros(len(a)), np.ones(len(a))]
    for k in range(3):
        count = hi[:, k] - lo[:, k]                         # faces crossed along this axis
        e = np.repeat(every, count)
        face = lo[e, k] + 1 + np.arange(e.size) - np.repeat(np.cumsum(count) - count, count)
        segment.append(e)
        t.append((face - a[e, k]) / (b[e, k] - a[e, k]))    # count > 0: the ends differ on this axis
    seg, cut = np.concatenate(segment), np.concatenate(t)
    order = np.lexsort((cut, seg))
    seg, cut = seg[order], cut[order]
    piece = seg[1:] == seg[:-1]
    e = seg[:-1][piece]
    middle = a[e] + ((cut[:-1][piece] + cut[1:][piece]) / 2)[:, None] * (b[e] - a[e])
    return e, np.clip(np.floor(middle).astype(np.int64), lo[e], hi[e])


class _Polygons:
    """zyx instance ids: each object's id at the voxels of its points and lines; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the scene is read at open): the harness may search it

    def __init__(self, grid: _Grid, ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = grid.shape
        self.voxel_size_nm: dict[str, float] | None = grid.voxel_size_nm
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one entry per marked voxel: where two objects meet, the lower id keeps the voxel
        nz, ny, nx = grid.shape
        flat = (zyx[:, 0] * ny + zyx[:, 1]) * nx + zyx[:, 2]
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(self.dtype)
        self._at = np.unravel_index(flat[first], grid.shape)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                to[range(n)[sel]] = 0                   # an int out of range raises IndexError, like numpy
                sizes.append(1)
            kept.append(isinstance(sel, slice))
            place.append(to)
        out = np.zeros(sizes, self.dtype)
        z, y, x = (to[at] for to, at in zip(place, self._at))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = self._ids[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def _label(grid: _Grid, objects: Objects, folder: str, t: int, close: bool, url: str, offers: str) -> _Polygons:
    """The objects of one scene folder, drawn on the image's grid."""
    chosen = [o for o in objects if o[0] == folder]
    if not chosen:
        raise ValueError(f"params.folder {folder!r} is not a scene folder holding Measurement Points objects; {offers}")
    ids, voxels = [], []
    points = outside = 0
    for number, (_, name, mode, at, times) in enumerate(chosen, 1):
        at = (at[times == t] - grid.low) / grid.step        # in voxels of the grid: voxel i spans [i, i + 1)
        points += len(at)
        if len(at) > 1 and mode != POLYGON:
            raise ValueError(f"{url}: object {name!r} of scene folder {folder!r} has LineMode {mode!r}; this snippet "
                             f"draws objects whose LineMode is {POLYGON!r} (points joined in file order) and does "
                             "not know how another mode joins them")
        marked = [np.floor(at).astype(np.int64)]
        a, b = (at, np.roll(at, -1, axis=0)) if close and len(at) > 2 else (at[:-1], at[1:])
        if len(a):
            marked.append(_crossed(*_clipped(a, b, grid.size.astype(np.float64)))[1])
        marked = np.concatenate(marked)
        inside = ((marked >= 0) & (marked < grid.size)).all(axis=1)
        outside += int(((marked[:len(at)] < 0) | (marked[:len(at)] >= grid.size)).any(axis=1).sum())
        voxels.append(marked[inside][:, ::-1])              # x, y, z -> z, y, x
        ids.append(np.full(int(inside.sum()), number, np.int64))
    ids, voxels = np.concatenate(ids), np.concatenate(voxels)
    if not ids.size:
        seen = sorted({int(v) for o in chosen for v in o[4]})
        raise ValueError(f"{url}: scene folder {folder!r} marks no voxel of the image at time point {t}: its "
                         f"{len(chosen)} object(s) have {points} point(s) with that TimeIndex ({outside} outside the "
                         f"image, which spans {grid.low.tolist()} to {grid.high.tolist()} {grid.unit} in x, y, z); the "
                         f"folder's points have TimeIndex {seen}")
    return _Polygons(grid, ids, voxels)


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one Imaris file per array, got {len(src.urls)} urls")
    url = src.urls[0]
    channel, folder = src.params.get("channel"), src.params.get("folder")
    t, close = src.params.get("timepoint"), src.params.get("close", False)
    try:
        fh: BinaryIO = io.open(url)
        f, access = h5py.File(fh, "r"), "chunk"
    except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
        f, access = h5py.File(io.fetch(url), "r", locking=False), "file"
    keep = False
    try:
        grid = _Grid(f, url)
        times = _timepoints(f)
        if not times:
            raise ValueError(f"{url}: no group {LEVEL}/TimePoint <t> in the file, so no image; {LEVEL} holds "
                             f"{sorted(f[LEVEL].keys())[:SHOWN] if isinstance(f.get(LEVEL), h5py.Group) else 'nothing'}")
        if (channel is None) == (folder is None) or (t is None and len(times) > 1) or (t is not None and (
                not _whole(t) or t not in times)):
            asked = (f"channel {channel!r}, folder {folder!r}" if (channel is None) == (folder is None)
                     else f"timepoint {t!r}")
            raise ValueError(f"params must name exactly one of `channel` (the image: a channel number) and `folder` "
                             f"(a label: a scene folder), and `timepoint` where the file has several; got {asked}. "
                             f"{_offers(f, url, _scene(f, url), times, t if _whole(t) else None)}")
        t = times[0] if t is None else t
        if not isinstance(close, bool) or (close and folder is None):
            raise ValueError(f"params.close must be true or false and goes with `folder`, got {close!r}: false "
                             "(default) joins an object's points in file order, true also the last to the first")
        if folder is not None:
            objects = _scene(f, url)
            offers = _offers(f, url, objects, times, t)
            if objects is None or not isinstance(folder, str):
                raise ValueError(f"params.folder {folder!r} cannot be read as a label; {offers}")
            return _label(grid, objects, folder, t, close, url, offers)
        ds = f.get(f"{LEVEL}/TimePoint {t}/Channel {channel}/Data") if _whole(channel) else None
        if not isinstance(ds, h5py.Dataset):
            raise ValueError(f"params.channel {channel!r} is not a channel of the image; "
                             f"{_offers(f, url, _scene(f, url), times, t)}")
        own = [_text(ds.parent, f"ImageSize{k}") for k in "ZYX"]
        if (ds.ndim != 3 or ds.dtype.kind not in "biuf" or any(s < n for s, n in zip(ds.shape, grid.shape))
                or any(o is not None and o != str(n) for o, n in zip(own, grid.shape))):
            raise ValueError(f"{url}: {ds.name} is {ds.dtype} {list(ds.shape)} with ImageSizeZ, Y, X {own}, which "
                             f"does not hold the image of {IMAGE}: Z, Y, X {list(grid.shape)}")
        keep = True
        return _Channel(f, ds, grid, access)
    finally:
        if not keep:
            f.close()
