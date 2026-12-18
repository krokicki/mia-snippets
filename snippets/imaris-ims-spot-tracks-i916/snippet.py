"""The spots of one Imaris Spots object at one time point, as a zyx points label on the grid of the file's image.
The file is an Imaris image (.ims, or .h5 as Zenodo 14551288 names its movies: the HDF5 "Imaris 5.5" format), at a
plain URL or in a zip member.

A Spots object is not a channel of DataSet/. Imaris (8 and later) keeps it in Scene8/Content/Points<K>:

- attributes Name (what the scene tree shows: 'apo ch1') and Unit;
- Spot: one row per spot, (ID, PositionX, PositionY, PositionZ, Radius), positions in the image's unit, the rows in
  the order of their time points;
- SpotTimeOffset: (ID, IndexBegin, IndexEnd), one row per time point that has spots: ID is the time index, the T of
  the image's 'TimePoint T', and the rows IndexBegin..IndexEnd - 1 of Spot are its spots;
- MainTrackTable: the names of the tables of the object's tracks, Track0 and TrackObject0. Track0 has one row per
  track, (ID, IndexTrackObjectBegin, IndexTrackObjectEnd, ...): ID is the TrackID Imaris shows and exports
  (1000000000 and up), and the rows Begin..End - 1 of TrackObject0 (ID_Object) are the IDs of its spots. An object
  whose spots were never joined has neither table.

The image is DataSet/ResolutionLevel 0/TimePoint T/Channel C/Data; its size is Z, Y, X of DataSetInfo/Image
(ImageSizeZ/Y/X of a Channel group; the stored arrays are padded beyond it) and it spans ExtMin0..2 to ExtMax0..2
along x, y, z in `Unit`.

A spot lies in voxel floor((position - ExtMin) / voxel size), voxel size = (ExtMax - ExtMin) / (X, Y, Z): x the
column, y the row, z the plane. That voxel holds 1 + (TrackID - 1000000000) of the spot's track, the same value at
every time point of the track, or 1 + the spot's ID when it is in no track; every other voxel is 0.
"""
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "imaris-ims-spot-tracks-i916"
AXES = "zyx"                                    # the order Imaris stores Data in
LEVEL0 = "DataSet/ResolutionLevel 0"            # the full-resolution image; the other levels are its pyramid
IMAGE = "DataSetInfo/Image"
CONTENT = "Scene8/Content"                      # the objects of the Surpass scene, as Imaris 8 and later write them
OLD_CONTENT = "Scene/Content"                   # the same objects as earlier versions wrote them: not read
POINTS, SURFACES = "Points", "Surfaces"         # Points<K>: a Spots object; Surfaces<K>: a Surfaces object (meshes)
TRACK_BASE = 1_000_000_000                      # Imaris numbers tracks from here
SIZE = ("ImageSizeZ", "ImageSizeY", "ImageSizeX")
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "mm": 1e6, "cm": 1e7, "m": 1e9}
LISTED = 40                                     # objects, and members of a group, named in an error
TEXT = 60                                       # characters kept of a name the file states


def _text(attrs: h5py.AttributeManager, name: str) -> str | None:
    """An Imaris attribute as text: the characters of its array joined (a scalar string or a number, as Imaris
    stores some, is read too). None when the attribute is missing or cannot be read as text."""
    if name not in attrs:
        return None
    try:
        value = np.asarray(attrs[name])
    except (TypeError, ValueError, OSError):
        return None
    parts = [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in value.ravel().tolist()]
    return "".join(parts).replace("\x00", "").strip()


def _number(attrs: h5py.AttributeManager, name: str) -> float | None:
    """An attribute as a finite number, or None."""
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


def _holds(group: h5py.Group) -> str:
    names = sorted(group)
    more = f" and {len(names) - LISTED} more" if len(names) > LISTED else ""
    return ", ".join(_shown(n) for n in names[:LISTED]) + more or "nothing"


def _numbered(group: object, prefix: str) -> list[int]:
    """The numbers n of the members named '<prefix><n>' of a group, ascending, by name alone: none is opened."""
    if not isinstance(group, h5py.Group):
        return []
    return sorted(int(name[len(prefix):]) for name in group
                  if name.startswith(prefix) and name[len(prefix):].isdecimal())


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _runs(values: object) -> str:
    """Whole numbers as the runs they form: 0..11, 26..32."""
    numbers = sorted({int(v) for v in np.asarray(values).ravel().tolist()})
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    shown = [str(a) if a == b else f"{a}..{b}" for a, b in runs[:LISTED]]
    return ", ".join(shown) + (f" and {len(runs) - LISTED} more runs" if len(runs) > LISTED else "") or "none"


def _table(group: h5py.Group, name: str, fields: tuple[str, ...]) -> np.ndarray | None:
    """A table of the scene (a 1D compound dataset) with at least `fields`; None when the group has no such table."""
    ds = group.get(name)
    if not isinstance(ds, h5py.Dataset) or ds.ndim != 1 or ds.dtype.names is None \
            or any(n not in ds.dtype.names for n in fields):
        return None
    return np.asarray(ds[()])


def _image_size(attrs: h5py.AttributeManager, names: tuple[str, str, str]) -> tuple[int, int, int] | None:
    """An image size (z, y, x) from three attributes; None unless all three are whole numbers above 0."""
    size: list[int] = []
    for name in names:
        v = _number(attrs, name)
        if v is None or v < 1 or v != int(v):
            return None
        size.append(int(v))
    return size[0], size[1], size[2]


class _Grid:
    """The image as the file states it: its size in voxels and where it lies in the file's unit."""

    def __init__(self, f: h5py.File, url: str) -> None:
        info = f.get(IMAGE)
        if not isinstance(info, h5py.Group) or not isinstance(f.get(LEVEL0), h5py.Group):
            raise ValueError(f"{url} is not an Imaris 5.5 file: it needs the groups {IMAGE} and {LEVEL0}; its top "
                             f"level holds {_holds(f)}")
        self.times: list[int] = _numbered(f[LEVEL0], "TimePoint ")
        shape = _image_size(info.attrs, ("Z", "Y", "X"))
        low = [_number(info.attrs, f"ExtMin{k}") for k in range(3)]         # x, y, z
        high = [_number(info.attrs, f"ExtMax{k}") for k in range(3)]
        if shape is None or None in low + high or any(b <= a for a, b in zip(low, high)):
            said = {k: _text(info.attrs, k) for k in ("X", "Y", "Z", "ExtMin0", "ExtMin1", "ExtMin2", "ExtMax0",
                                                      "ExtMax1", "ExtMax2")}
            raise ValueError(f"{url}: {IMAGE} does not give the image's grid (X, Y, Z whole numbers from 1; "
                             f"ExtMin0..2 and ExtMax0..2 numbers, each ExtMax above its ExtMin): {said}")
        self.shape: tuple[int, int, int] = shape                            # z, y, x
        self.size = np.array(shape[::-1], np.int64)                         # x, y, z
        self.low = np.array(low, np.float64)                                # ExtMin: the outer corner of voxel 0
        self.high = np.array(high, np.float64)
        self.step = (self.high - self.low) / self.size                      # one voxel, in the file's unit
        self.unit: str = _text(info.attrs, "Unit") or ""
        to_nm = UNIT_NM.get(self.unit.lower())
        # the extents are decimal text (772.54): 9 significant digits drop the noise of the division
        self.voxel_size_nm: dict[str, float] | None = None if to_nm is None else {
            axis: float(f"{self.step[k] * to_nm:.9g}") for axis, k in (("z", 2), ("y", 1), ("x", 0))}

    def check_channels(self, f: h5py.File, t: int, url: str) -> None:
        """The size the image's own channels state at this time point is the grid's: a raw read by its
        ImageSizeZ/Y/X then has the label's shape."""
        group = f[f"{LEVEL0}/TimePoint {t}"]
        for c in _numbered(group, "Channel ")[:1]:
            own = _image_size(group[f"Channel {c}"].attrs, SIZE)
            if own is not None and own != self.shape:
                raise ValueError(f"{url} states two sizes (z, y, x) for its image: ImageSizeZ/Y/X {list(own)} on "
                                 f"{LEVEL0}/TimePoint {t}/Channel {c} and Z, Y, X {list(self.shape)} on {IMAGE}")

    def says(self) -> str:
        return (f"the image has time points {_runs(self.times)} (`timepoint`: the T of 'TimePoint T') and is "
                f"{list(self.shape)} voxels (z, y, x) from {self.low.tolist()} to {self.high.tolist()} "
                f"{self.unit or '(no unit)'} (x, y, z)")


class _Spots:
    """One Points<K> folder of the scene: the position, the time index and the label value of each of its spots.
    `problem` says why the folder cannot be read as a Spots object, instead of raising, so that a list of the
    file's objects can name it."""

    def __init__(self, content: h5py.Group, k: int) -> None:
        self.k = k
        self.name = self.unit = ""
        self.problem: str | None = None
        self.tracks = 0
        self.xyz = np.zeros((0, 3), np.float64)
        self.time = np.zeros(0, np.int64)       # per spot: its time index, -1 when no row of SpotTimeOffset has it
        self.value = np.zeros(0, np.int64)      # per spot: what its voxel holds
        group = content.get(f"{POINTS}{k}")
        if not isinstance(group, h5py.Group):
            self.problem = "is not a group"
            return
        self.name = _text(group.attrs, "Name") or ""
        self.unit = _text(group.attrs, "Unit") or ""
        try:
            self._read(group)
        except ValueError as e:
            self.problem = str(e)

    def _read(self, group: h5py.Group) -> None:
        spot = _table(group, "Spot", ("ID", "PositionX", "PositionY", "PositionZ"))
        offsets = _table(group, "SpotTimeOffset", ("ID", "IndexBegin", "IndexEnd"))
        if spot is None or offsets is None:
            raise ValueError("has no tables Spot (ID, PositionX, PositionY, PositionZ) and SpotTimeOffset (ID, "
                             f"IndexBegin, IndexEnd); it holds {_holds(group)}")
        n = len(spot)
        ids = spot["ID"].astype(np.int64)
        if len(set(ids.tolist())) != n or (n and int(ids.min()) < 0):
            raise ValueError("has a Spot table whose IDs repeat or are below 0, so they are not one number per spot")
        time = np.full(n, -1, np.int64)
        for t, a, b in zip(*(offsets[k].tolist() for k in ("ID", "IndexBegin", "IndexEnd"))):
            if not 0 <= a <= b <= n:
                raise ValueError(f"has the SpotTimeOffset row ({t}, {a}, {b}), which is not a range of the {n} rows "
                                 "of Spot")
            time[a:b] = t
        value = ids + 1
        tracked = np.zeros(n, bool)
        main = _table(group, "MainTrackTable", ("TrackName", "TrackObjectName"))
        if main is not None and len(main):
            names = [v.decode("utf-8", "replace").strip("\x00 ") if isinstance(v, bytes) else str(v)
                     for v in (main[0]["TrackName"], main[0]["TrackObjectName"])]
            track = _table(group, names[0], ("ID", "IndexTrackObjectBegin", "IndexTrackObjectEnd"))
            member = _table(group, names[1], ("ID_Object",))
            if track is None or member is None:
                raise ValueError(f"names its track tables {names[0]!r} and {names[1]!r} (MainTrackTable), which it "
                                 "does not hold as (ID, IndexTrackObjectBegin, IndexTrackObjectEnd) and (ID_Object); "
                                 f"it holds {_holds(group)}")
            row_of = {i: row for row, i in enumerate(ids.tolist())}
            members = member["ID_Object"].tolist()
            for tid, a, b in zip(*(track[k].tolist() for k in ("ID", "IndexTrackObjectBegin", "IndexTrackObjectEnd"))):
                rows = [row_of.get(o, -1) for o in members[a:b]] if 0 <= a <= b <= len(members) else [-1]
                if tid < TRACK_BASE or -1 in rows or len(set(rows)) != len(rows) or tracked[rows].any():
                    raise ValueError(f"has the {names[0]} row ({tid}, {a}, {b}), which is not a track as this snippet "
                                     f"reads one: a TrackID from {TRACK_BASE}, and a range of {names[1]} "
                                     f"({len(members)} rows) naming spots of the Spot table, each once and in no "
                                     "other track")
                tracked[rows] = True
                value[rows] = tid - TRACK_BASE + 1
            self.tracks = len(track)
            both = np.intersect1d(value[tracked], value[~tracked])
            if both.size:
                raise ValueError(f"has spots in no track whose 1 + ID ({_runs(both)}) is also 1 + (TrackID - "
                                 f"{TRACK_BASE}) of a track, so the two would share a label value")
        if n and int(value.max()) > np.iinfo(np.uint32).max:
            raise ValueError(f"has label values up to {int(value.max())}, beyond uint32")
        self.xyz = np.stack([spot[k].astype(np.float64) for k in ("PositionX", "PositionY", "PositionZ")], axis=1)
        self.time, self.value = time, value

    def says(self) -> str:
        """The object as a binding chooses it: its number, name, spots, tracks and time points."""
        head = f"{self.k} {_shown(self.name)}"
        if self.problem is not None:
            return f"{head} (not readable: {POINTS}{self.k} {self.problem})"
        tracks = f"{self.tracks} track{'' if self.tracks == 1 else 's'}" if self.tracks else "no track"
        return (f"{head} ({len(self.time)} spot{'' if len(self.time) == 1 else 's'} in {tracks}, at time points "
                f"{_runs(self.time[self.time >= 0])})")


def _surfaces(content: h5py.Group, k: int) -> str:
    """A Surfaces<K> folder as an error names it: this snippet does not read meshes."""
    group = content.get(f"{SURFACES}{k}")
    if not isinstance(group, h5py.Group):
        return f"{SURFACES}{k}"
    offsets = _table(group, "SurfaceTimeOffset", ("ID", "IndexBegin", "IndexEnd"))
    count = "" if offsets is None else (f" ({int((offsets['IndexEnd'] - offsets['IndexBegin']).sum())} surfaces, at "
                                        f"time points {_runs(offsets['ID'])})")
    return f"{SURFACES}{k} {_shown(_text(group.attrs, 'Name'))}{count}"


def _offers(f: h5py.File, url: str, grid: _Grid) -> str:
    """What a binding can choose in this file: its Spots objects, each with its name, spots, tracks and time
    points, and the image's time points. The other objects of the scene are named, so that no one looks for them
    here."""
    content = f.get(CONTENT)
    if not isinstance(content, h5py.Group):
        old = f.get(OLD_CONTENT)
        older = (f"; {OLD_CONTENT} (the layout before Imaris 8: CoordsXYZR, Time, Edges, no TrackIDs), which this "
                 f"snippet does not read, holds {_holds(old)}") if isinstance(old, h5py.Group) else ""
        return f"{url} has no group {CONTENT}, so no Spots object: its top level holds {_holds(f)}{older}; {grid.says()}"
    numbers = _numbered(content, POINTS)
    rows = [_Spots(content, k).says() for k in numbers[:LISTED]] + [str(k) for k in numbers[LISTED:]]
    said = [f"Spots objects (`spots`: the K of {CONTENT}/{POINTS}<K>; each with its name, its spots and tracks and "
            f"the time points that have spots): {'; '.join(rows) or 'none'}"]
    surfaces = _numbered(content, SURFACES)
    if surfaces:
        said.append("Surfaces objects (triangle meshes, which this snippet does not read): "
                    + "; ".join([_surfaces(content, k) for k in surfaces[:LISTED]]
                                + [f"{SURFACES}{k}" for k in surfaces[LISTED:]]))
    others = [n for n in sorted(content) if not (n.startswith(POINTS) and n[len(POINTS):].isdecimal())
              and not (n.startswith(SURFACES) and n[len(SURFACES):].isdecimal())]
    if others:
        said.append("other objects (not read): " + ", ".join(_shown(n) for n in others[:LISTED])
                    + (f" and {len(others) - LISTED} more" if len(others) > LISTED else ""))
    return f"{url} offers " + ". ".join(said) + f". And {grid.says()}"


class _Points:
    """zyx label of one time point of a Spots object: each spot's value at its voxel, every other voxel 0."""
    axes: str = AXES
    access: str = "plane"       # a plane costs no bytes (the tables are read at open): the harness may search it

    def __init__(self, grid: _Grid, dtype: np.dtype, values: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = grid.shape
        self.dtype: np.dtype = dtype
        self.voxel_size_nm: dict[str, float] | None = grid.voxel_size_nm
        # one entry per marked voxel: where two spots share a voxel, the lower value keeps it
        flat = np.ravel_multi_index(tuple(zyx.T), grid.shape)
        order = np.lexsort((values, flat))
        flat, values = flat[order], values[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._values = values[first].astype(dtype)
        self._at = np.unravel_index(flat[first], grid.shape)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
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
        out[z[hit], y[hit], x[hit]] = self._values[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def _label(f: h5py.File, url: str, spots: object, t: object) -> _Points:
    grid = _Grid(f, url)
    content = f.get(CONTENT)
    numbers = _numbered(content, POINTS)
    if spots is None and len(numbers) == 1:
        spots = numbers[0]                      # nothing to choose
    if not _whole(spots) or spots not in numbers:
        raise ValueError(f"params.spots must be the number K of a Spots object of the file ({CONTENT}/{POINTS}<K>), "
                         f"got {spots!r}; {_offers(f, url, grid)}")
    if t is None and len(grid.times) == 1:
        t = grid.times[0]
    if not _whole(t) or t not in grid.times:
        raise ValueError(f"params.timepoint must be a time point of the image (the T of {LEVEL0}/TimePoint T), got "
                         f"{t!r}; {_offers(f, url, grid)}")
    grid.check_channels(f, t, url)
    obj = _Spots(content, spots)
    if obj.problem is not None:
        raise ValueError(f"{url}: {CONTENT}/{POINTS}{spots} {obj.problem}")
    if obj.unit and grid.unit and obj.unit.lower() != grid.unit.lower():
        raise ValueError(f"{url}: Spots object {obj.says()} gives its positions in {_shown(obj.unit)} and the image "
                         f"its extent in {_shown(grid.unit)}; this snippet places spots that share the image's unit")
    xyz = obj.xyz[obj.time == t]
    values = obj.value[obj.time == t]
    finite = np.isfinite(xyz).all(axis=1)
    at = np.floor((xyz[finite] - grid.low) / grid.step).astype(np.int64)    # voxel i spans [i, i + 1) voxel sizes
    inside = ((at >= 0) & (at < grid.size)).all(axis=1)
    if not inside.any():
        why = (f"none of its {len(xyz)} spot(s) there lies inside the image" if len(xyz) else
               f"it has spots at time points {_runs(obj.time[obj.time >= 0])} only")
        raise ValueError(f"Spots object {spots} {_shown(obj.name)} marks no voxel at time point {t}: {why}; "
                         f"{_offers(f, url, grid)}")
    # one dtype for every time point of the object
    dtype = np.dtype("uint16" if int(obj.value.max()) <= np.iinfo(np.uint16).max else "uint32")
    return _Points(grid, dtype, values[finite][inside], at[inside][:, ::-1])    # x, y, z -> z, y, x


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads one Imaris file per array, got {len(src.urls)} urls")
    url = src.urls[0]
    try:
        try:
            fh: BinaryIO = io.open(url)
            f = h5py.File(fh, "r")
        except NeedsFetch:      # deflated member, or a server without Range: stage the whole file
            path: Path = io.fetch(url)
            f = h5py.File(path, "r", locking=False)
    except OSError as e:
        if "signature" not in str(e):
            raise
        raise ValueError(f"{url} is not an HDF5 file, so not an Imaris 5.5 image (.ims files written before "
                         "Imaris 5.5 are another format, which this snippet does not read)") from e
    try:        # the tables are held by the array: the file is not needed after open
        return _label(f, url, src.params.get("spots"), src.params.get("timepoint"))
    finally:
        f.close()
