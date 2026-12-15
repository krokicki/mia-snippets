"""The brush labels of an ilastik Pixel Classification project (.ilp, an HDF5 file) that is a member of a zip, one
plane per image file of the same zip (zyx in the order of the files' names, or yx for one file; 0 = not labelled).

ilastik keeps what a user painted as sparse blocks: `PixelClassification/LabelSets/labelsNNN` is the label set
of lane NNN (one lane per input image), and holds datasets `blockNNNN` whose `blockSlice` attribute, e.g.
'[759:945,766:1008,0:1]', says where in the lane's image the block lies. A plane of this array is a lane's
blocks written at those places into zeros of the image's size, which the project states for every lane
(`Input Data/infos/laneNNNN/Raw Data/shape` and `axistags`). The values are the stored ones: 0 where nothing
was painted, k for the k-th name of `PixelClassification/LabelNames`.

A block has the axes of its lane's image, or those and one channel axis after them: ilastik gives the labels of
an image without a channel axis (a grey image whose lane states axes 'yx' and a shape of two entries) blocks of
three entries, y, x and the one channel 0:1.

The planes follow the image files, not the lanes: `params.images` is a glob over the zip's members, the same
files in the same order as the paired raw's, and each file is given the lane that names it, by the last part of
the lane's `filePath` or by its `nickname`. Nothing is taken from the order of the lanes. Images of several
sizes are one array only on a canvas (`params.canvas`): each image's labels in the centre of its plane, as the
canvas readers of the raw place the image.
"""
import json
import math
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "ilastik-pixel-labels-zip-i563"
INFOS = "Input Data/infos"
ROLE = "Raw Data"                                # the role whose image the labels are painted over
LABEL_SETS = "PixelClassification/LabelSets"
LABEL_NAMES = "PixelClassification/LabelNames"
LISTED = 40                                      # lanes, members or blocks named in an error
BLOCK_SLICE = re.compile(r"\[\s*\d+\s*:\s*\d+\s*(,\s*\d+\s*:\s*\d+\s*)*\]")
ORDERS = ("name", "natural")
# nanometres per unit of a lane's `axis_units`, for the pixel size its axistags state
UNIT_NM = {"nm": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "microns": 1e3, "micrometer": 1e3,
           "micrometers": 1e3, "micrometre": 1e3, "micrometres": 1e3, "mm": 1e6}

Box = tuple[int, int, int, int]                  # y0, y1, x0, x1 in the lane's image
Size = tuple[int, int]                           # height, width


class _Lane:
    """One input image of the project and the label blocks painted over it."""

    def __init__(self, name: str, number: int, info: h5py.Group | None) -> None:
        self.name, self.number = name, number
        self.file_path: str | None = _text(info, "filePath")
        self.nickname: str | None = _text(info, "nickname")
        self.axes: str | None = _axes(info)
        self.image_shape: tuple[int, ...] | None = _shape(info)
        self.pixel_nm: tuple[float, float] | None = _pixel_nm(info)     # of y and x, when the lane states it
        self.label_set: h5py.Group | None = None
        self.blocks: list[tuple[Box, str, h5py.Dataset]] | None = None      # filled by `index`

    @property
    def file_name(self) -> str | None:
        """The last part of filePath, whichever way its slashes lean."""
        return re.split(r"[/\\]", self.file_path)[-1] if self.file_path else None

    @property
    def labelled(self) -> bool:
        return self.label_set is not None and any(isinstance(d, h5py.Dataset) for d in self.label_set.values())

    def names(self, member: str) -> bool:
        """Whether this lane is the image `member`: its filePath ends in the member's file name, or its nickname
        is that name (ilastik's default nickname is the file name without its extension)."""
        base = member.rsplit("/", 1)[-1]
        return base == self.file_name or self.nickname in (base, base.rsplit(".", 1)[0])

    def size(self) -> Size | None:
        """Height and width of the lane's image, when the project states them."""
        if self.axes is None or self.image_shape is None or len(self.axes) != len(self.image_shape):
            return None
        if not {"y", "x"} <= set(self.axes):
            return None
        return self.image_shape[self.axes.index("y")], self.image_shape[self.axes.index("x")]

    def describe(self) -> str:
        n = sum(isinstance(d, h5py.Dataset) for d in self.label_set.values()) if self.label_set is not None else 0
        return f"{self.name} (filePath {self.file_path!r}, nickname {self.nickname!r}, {n} label blocks)"

    def index(self) -> list[tuple[Box, str, h5py.Dataset]]:
        """The lane's blocks with their place in the image and their axes, checked: each `blockSlice` has one
        range per axis of the image, or those and one more for a channel axis the image does not have; the
        dataset has that extent, lies inside the image and is one plane of every axis but y and x; and no two
        blocks cover the same pixel."""
        if self.blocks is not None:
            return self.blocks
        size = self.size()
        if size is None:
            raise ValueError(f"{self.describe()} holds labels, but the project does not state its image's axes "
                             f"and shape with y and x among them (axistags {self.axes!r}, shape "
                             f"{list(self.image_shape) if self.image_shape else None}), so its blocks cannot be "
                             "placed")
        assert self.axes is not None and self.image_shape is not None and self.label_set is not None
        blocks: list[tuple[Box, str, h5py.Dataset]] = []
        for key in sorted(self.label_set):
            ds = self.label_set[key]
            if not isinstance(ds, h5py.Dataset):
                continue
            where = f"{LABEL_SETS}/{self.label_set.name.rsplit('/', 1)[-1]}/{key}"
            raw = ds.attrs.get("blockSlice")
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if not isinstance(text, str) or not BLOCK_SLICE.fullmatch(text.strip()):
                raise ValueError(f"{where}: its blockSlice attribute is {text!r}, not '[a:b,c:d,...]', so the "
                                 "block cannot be placed")
            ranges = [tuple(int(v) for v in part.split(":")) for part in text.strip().strip("[]").split(",")]
            # the block's axes: the image's, or the image's and the channel axis that ilastik adds after them
            # to the labels of an image stored without one
            if len(ranges) == ds.ndim == len(self.axes):
                axes, extents = self.axes, self.image_shape
            elif len(ranges) == ds.ndim == len(self.axes) + 1 and "c" not in self.axes:
                axes, extents = self.axes + "c", (*self.image_shape, 1)
            else:
                raise ValueError(f"{where}: blockSlice {text!r} and the block's shape {list(ds.shape)} do not "
                                 f"both have one entry per axis of the lane's image (axes {self.axes!r}, shape "
                                 f"{list(self.image_shape)}), nor one more for a channel axis after them that "
                                 "the image does not have, so the block's axes are not stated")
            for a, (lo, hi), n, extent in zip(axes, ranges, ds.shape, extents):
                inside = extent if a in "yx" else 1     # labels have one plane where the image has channels
                if not (0 <= lo < hi <= inside and hi - lo == n):
                    more = ("" if a in "yx" else "; a block is the one plane 0:1 of every axis but y and x: this "
                            "snippet reads labels painted on single 2D images, not on a volume or a time series")
                    raise ValueError(f"{where}: blockSlice {text!r} for a block of shape {list(ds.shape)} does "
                                     f"not fit the lane's image (axes {self.axes!r}, shape "
                                     f"{list(self.image_shape)}; the block's axes {axes!r}) along {a!r}{more}")
            if ds.dtype.kind not in "ui":
                raise ValueError(f"{where}: dtype {ds.dtype}, not whole-number label values")
            (y0, y1), (x0, x1) = ranges[axes.index("y")], ranges[axes.index("x")]
            blocks.append(((y0, y1, x0, x1), axes, ds))
        for i, (a, _, da) in enumerate(blocks):
            for b, _, db in blocks[:i]:
                if a[0] < b[1] and b[0] < a[1] and a[2] < b[3] and b[2] < a[3]:
                    raise ValueError(f"{da.name} and {db.name} cover the same pixels (y {a[0]}:{a[1]}, x "
                                     f"{a[2]}:{a[3]} and y {b[0]}:{b[1]}, x {b[2]}:{b[3]}); ilastik writes "
                                     "blocks that do not overlap, and which of the two holds a pixel's label "
                                     "is not stated")
        self.blocks = blocks
        return blocks

    def paint(self, out: np.ndarray, y0: int, x0: int) -> None:
        """Write the lane's labels into `out`, whose corner is pixel (y0, x0) of the image (negative where
        `out` begins in a canvas's margin). Only the parts of the blocks that lie under `out` are read."""
        for (by0, by1, bx0, bx1), axes, ds in self.index():
            ya, yb = max(by0, y0), min(by1, y0 + out.shape[0])
            xa, xb = max(bx0, x0), min(bx1, x0 + out.shape[1])
            if ya >= yb or xa >= xb:
                continue
            part = ds[tuple(slice(ya - by0, yb - by0) if a == "y" else slice(xa - bx0, xb - bx0) if a == "x" else 0
                            for a in axes)]
            out[ya - y0:yb - y0, xa - x0:xb - x0] = part.T if axes.index("x") < axes.index("y") else part


class _Plane:
    """One image file: the lane that holds its labels (None: nobody painted on it) and where the image's
    corner lies in the array's plane (0, 0 unless the plane is a canvas)."""

    def __init__(self, member: str, lane: _Lane | None, corner: tuple[int, int]) -> None:
        self.member, self.lane, self.corner = member, lane, corner


class _Labels:
    def __init__(self, f: h5py.File, planes: list[_Plane], size: Size, axes: str, names: list[str], access: str,
                 voxel_size_nm: dict[str, float] | None) -> None:
        self._f, self._planes, self._names = f, planes, names
        self.axes: str = axes
        self.shape: tuple[int, ...] = (len(planes), *size) if "z" in axes else size
        kinds = [ds.dtype for p in planes if p.lane is not None for _, _, ds in p.lane.index()]
        self.dtype: np.dtype = np.dtype(np.result_type(*kinds)) if kinds else np.dtype(np.uint8)
        self.access: str = access
        self.voxel_size_nm: dict[str, float] | None = voxel_size_nm

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = tuple(region.get(a, slice(None)) for a in "yx")
        if "z" not in self.axes:
            return self._plane(0, sel)
        z = region.get("z", slice(None))
        if not isinstance(z, slice):
            return self._plane(range(self.shape[0])[z], sel)        # IndexError when out of range, like numpy
        planes = [self._plane(k, sel) for k in range(self.shape[0])[z]]
        if not planes:      # an empty z range, as numpy
            return np.empty((0, *np.empty(self.shape[1:], self.dtype)[sel].shape), self.dtype)
        return np.stack(planes)

    def _plane(self, k: int, sel: tuple[int | slice, ...]) -> np.ndarray:
        """The region `sel` (y, x) of plane k: the lane's blocks painted into the smallest window that holds
        the region, then cut as numpy would cut the whole plane."""
        window: list[tuple[int, int]] = []
        within: list[int | slice] = []
        for s, n in zip(sel, self.shape[-2:]):
            if not isinstance(s, slice):
                i = range(n)[s]
                window.append((i, i + 1))
                within.append(0)
                continue
            r = range(n)[s]
            lo, hi = (min(r[0], r[-1]), max(r[0], r[-1]) + 1) if len(r) else (0, 0)
            window.append((lo, hi))
            # the same rows inside the window: a backward slice stops before index -1, which numpy writes as None
            stop = r.stop - lo
            within.append(slice(r.start - lo, stop if stop >= 0 else None, r.step) if len(r) else slice(0, 0))
        (y0, y1), (x0, x1) = window
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        plane = self._planes[k]
        if plane.lane is not None and out.size:
            plane.lane.paint(out, y0 - plane.corner[0], x0 - plane.corner[1])
            if self._names and int(out.max()) > len(self._names):
                raise ValueError(f"plane {k} ({plane.member}, {plane.lane.name}) holds the label value "
                                 f"{int(out.max())}, but the project names {len(self._names)} labels "
                                 f"({', '.join(self._names)}); 0 is not labelled and k is the k-th name")
        return np.array(out[tuple(within)], order="C")


def _text(info: h5py.Group | None, key: str) -> str | None:
    """A text entry of a lane's info group, None when it is not there."""
    ds = info.get(key) if info is not None else None
    if not isinstance(ds, h5py.Dataset) or ds.shape != ():
        return None
    value = ds[()]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value if isinstance(value, str) else None


def _axes(info: h5py.Group | None) -> str | None:
    """The image's axis keys in storage order, from the lane's axistags (vigra's JSON), e.g. 'yxc'."""
    text = _text(info, "axistags")
    if text is None:
        return None
    try:
        keys = [a["key"] for a in json.loads(text)["axes"]]
    except (ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(k, str) and len(k) == 1 for k in keys) or len(set(keys)) != len(keys):
        return None
    return "".join(keys)


def _pixel_nm(info: h5py.Group | None) -> tuple[float, float] | None:
    """The pixel size along y and x in nanometres, when the lane states one: the `resolution` of each axis in
    its axistags (0 is vigra's "unknown") in the unit its `axis_units` names. None for a lane without both, or
    with a unit this snippet does not know."""
    try:
        resolution = {a["key"]: a.get("resolution") for a in json.loads(_text(info, "axistags") or "")["axes"]}
        units = json.loads(_text(info, "axis_units") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(units, dict):
        return None
    sizes: list[float] = []
    for a in "yx":
        r, unit = resolution.get(a), units.get(a)
        if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r) or r <= 0:
            return None
        if not isinstance(unit, str) or unit.strip() not in UNIT_NM:
            return None
        sizes.append(float(r) * UNIT_NM[unit.strip()])
    return sizes[0], sizes[1]


def _shape(info: h5py.Group | None) -> tuple[int, ...] | None:
    ds = info.get("shape") if info is not None else None
    if not isinstance(ds, h5py.Dataset) or ds.ndim != 1 or ds.dtype.kind not in "ui":
        return None
    return tuple(int(n) for n in ds[()])


def _number(name: str, prefix: str) -> int | None:
    digits = name[len(prefix):]
    return int(digits) if name.startswith(prefix) and digits.isdigit() else None


def _listed(rows: list[str]) -> str:
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"{'; '.join(rows[:LISTED]) or 'none'}{more}"


def _natural(member: str) -> tuple[list[tuple[int, int, str]], str]:
    """Sort key of a member by its file name with runs of digits compared as numbers (img_2 before img_10),
    ties by the whole member name."""
    base = member.rsplit("/", 1)[-1]
    return [(0, int(p), "") if i % 2 else (1, 0, p) for i, p in enumerate(re.split(r"([0-9]+)", base)) if p], member


def _ordered(matches: list[str], order: object, glob: str) -> list[str]:
    """The matched files in the order of the planes: by name as strings, or with digit runs as numbers. Where
    the two differ the binding has to say which the paired raw has."""
    if order is not None and order not in ORDERS:
        raise ValueError(f"params.order is {order!r}; it is 'name' (the member names sorted as strings: img_10 "
                         "before img_2) or 'natural' (the file names with runs of digits compared as numbers: "
                         "img_2 before img_10), whichever is the order of the paired raw's planes")
    by_name, natural = sorted(matches), sorted(matches, key=_natural)
    if order is None and by_name != natural:
        k = next(i for i, (a, b) in enumerate(zip(by_name, natural)) if a != b)
        raise ValueError(f"params.order is needed: the {len(matches)} files that params.images {glob!r} matches "
                         f"have two orders, which differ from plane {k} on: sorted by name as strings plane {k} "
                         f"is {by_name[k]!r} ('name'), with runs of digits compared as numbers it is "
                         f"{natural[k]!r} ('natural'). Give the order in which the paired raw's snippet stacks "
                         "these files (its README says which), so that plane k of the label is the labels of "
                         "plane k of the raw")
    return natural if order == "natural" else by_name


def _lanes(f: h5py.File, url: str) -> list[_Lane]:
    """The project's lanes, each with its label set. A file that is not a Pixel Classification project is
    refused with what it is."""
    infos, sets = f.get(INFOS), f.get(LABEL_SETS)
    if not isinstance(infos, h5py.Group) or not isinstance(sets, h5py.Group):
        workflow = _text(f, "workflowName")
        raise ValueError(f"{url} is not an ilastik Pixel Classification project with brush labels: it has "
                         f"{'no ' if not isinstance(infos, h5py.Group) else ''}'{INFOS}' and "
                         f"{'no ' if not isinstance(sets, h5py.Group) else ''}'{LABEL_SETS}' (workflowName "
                         f"{workflow!r}, top-level entries: {', '.join(sorted(f)) or 'none'}). The labels of "
                         "other workflows (Object Classification labels are one value per object, not pixels) "
                         "are not read by this snippet")
    lanes: dict[int, _Lane] = {}
    for name in sorted(infos):
        number = _number(name, "lane")
        if number is None or not isinstance(infos[name], h5py.Group):
            continue
        info = infos[name].get(ROLE)
        lanes[number] = _Lane(name, number, info if isinstance(info, h5py.Group) else None)
    for name in sorted(sets):
        number = _number(name, "labels")
        if number is None or not isinstance(sets[name], h5py.Group):
            continue
        if number not in lanes:
            raise ValueError(f"{url}: label set '{LABEL_SETS}/{name}' has no lane {number} under '{INFOS}' "
                             f"(lanes: {_listed([lane.name for lane in lanes.values()])}), so the image it "
                             "was painted over is not stated")
        lanes[number].label_set = sets[name]
    return [lanes[n] for n in sorted(lanes)]


def _assign(members: list[str], lanes: list[_Lane], url: str, glob: str) -> list[_Lane | None]:
    """For each image file the lane whose labels are its plane (None: the project has the image and no labels
    on it). A lane names a file by the last part of its filePath or by its nickname. Where labels depend on it
    the naming has to be unambiguous: a lane with labels names one file only, and a file has one lane with
    labels at most. Lanes without labels paint nothing, so which file they stand for changes no pixel."""
    offers = f"the project's lanes: {_listed([lane.describe() for lane in lanes])}"
    claims: dict[int, list[str]] = {}
    for member in members:
        for lane in lanes:
            if lane.names(member):
                claims.setdefault(lane.number, []).append(member)
    chosen: list[_Lane | None] = []
    for member in members:
        named = [lane for lane in lanes if lane.names(member)]
        if not named:
            raise ValueError(f"params.images {glob!r} matches {member!r}, which no lane of {url} names by the "
                             f"last part of its filePath or by its nickname; {offers}. The glob takes the image "
                             "files the project was painted on, the files of the paired raw")
        painted = [lane for lane in named if lane.labelled]
        if len(painted) > 1:
            raise ValueError(f"{member!r} is named by {len(painted)} lanes of {url} that hold labels: "
                             f"{_listed([lane.describe() for lane in painted])}; which of them is the file's "
                             "plane is not stated")
        for lane in painted:
            if len(claims[lane.number]) > 1:
                raise ValueError(f"{lane.describe()} of {url} holds labels and names {len(claims[lane.number])} "
                                 f"of the files params.images {glob!r} matches: "
                                 f"{_listed([repr(m) for m in claims[lane.number]])}; the image its labels were "
                                 "painted over is not stated. A glob that matches one of them leaves no doubt")
        chosen.append(painted[0] if painted else None)
    return chosen


def _sizes(members: list[str], lanes: list[_Lane], url: str) -> list[Size | None]:
    """Height and width of each file's image, as the lanes that name the file state them (None: none of them
    states a size). Lanes of one file that state different sizes raise."""
    sizes: list[Size | None] = []
    for member in members:
        stated: dict[Size, list[str]] = {}
        for lane in lanes:
            size = lane.size()
            if lane.names(member) and size is not None:
                stated.setdefault(size, []).append(lane.name)
        if len(stated) > 1:
            found = "; ".join(f"{h}x{w}: {', '.join(rows)}" for (h, w), rows in sorted(stated.items()))
            raise ValueError(f"the lanes of {url} that name {member!r} state several image sizes (height x "
                             f"width) for it: {found}; which of them is the file's is not stated")
        sizes.append(next(iter(stated)) if stated else None)
    return sizes


def _by_size(members: list[str], sizes: list[Size | None]) -> str:
    """The stated sizes with the files of each, for an error."""
    groups: dict[Size, list[str]] = {}
    for member, size in zip(members, sizes):
        if size is not None:
            groups.setdefault(size, []).append(repr(member))
    return "; ".join(f"{h}x{w}: {len(rows)} ({_listed(rows)})" for (h, w), rows in sorted(groups.items()))


def _canvas(value: object) -> Size | None:
    if value is None:
        return None
    if (not isinstance(value, list) or len(value) != 2
            or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in value)):
        raise ValueError(f"params.canvas is {value!r}; it is [height, width] of every plane, two whole numbers "
                         "above 0, the canvas of the paired raw (y and x of its shape)")
    return value[0], value[1]


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        raise OSError(f"{url} is not an HDF5 file that h5py can open, so not an ilastik project: {e}") from e


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1 or len(parts := src.urls[0].split("::")) != 2 or any(ch in parts[1] for ch in "*?["):
        raise ValueError(f"{NAME} reads one ilastik project that is a member of a zip, written '<zip url>::"
                         f"<member>.ilp', got {list(src.urls)}; the image files are named by params.images, a "
                         "glob over the same zip's members")
    url = src.urls[0]
    container = parts[0]
    glob = src.params.get("images")
    listing = [n for n in io.list(container) if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.images is needed: a glob over the member names of {container} that matches "
                         "the image files the project was painted on, the files of the paired raw (e.g. "
                         f"'folder/*.png'); the zip's members: {_listed(listing)}")
    matches = [n for n in listing if fnmatchcase(n, glob)]
    if not matches:
        raise ValueError(f"params.images {glob!r} matches no member of {container}; its members: "
                         f"{_listed(listing)}")
    members = _ordered(matches, src.params.get("order"), glob)
    count = src.params.get("count")
    if count is not None and count != len(members):
        raise ValueError(f"params.count is {count!r}, but params.images {glob!r} matches {len(members)} members "
                         f"of {container}: {_listed(members)}")
    axes = src.params.get("axes", "zyx")
    if axes not in ("zyx", "yx"):
        raise ValueError(f"params.axes is {axes!r}; it is 'zyx' (one z plane per matched file, the default) or "
                         "'yx' (the one matched file without a z axis, for a raw that is one image read as yx)")
    if axes == "yx" and len(members) != 1:
        raise ValueError(f"params.axes 'yx' is the labels of one image, but params.images {glob!r} matches "
                         f"{len(members)} members of {container}: {_listed(members)}. Give a glob or a name "
                         "that matches one of them, or leave axes out for one z plane per file")
    canvas = _canvas(src.params.get("canvas"))
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "plane"
    except NeedsFetch:      # a deflated member: stage the project whole
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    lanes = _lanes(f, url)
    chosen = _assign(members, lanes, url, glob)
    sizes = _sizes(members, lanes, url)
    stated = sorted({s for s in sizes if s is not None})
    for member, lane, stated_size in zip(members, chosen, sizes):
        if lane is not None and stated_size is None:
            raise ValueError(f"{lane.describe()} of {url}, the labels of {member!r}, states no image size "
                             f"(axistags {lane.axes!r}, shape "
                             f"{list(lane.image_shape) if lane.image_shape else None}), so its blocks cannot "
                             "be placed")
    if canvas is None:
        if not stated:
            raise ValueError(f"{url} states no image size for the files that params.images {glob!r} matches (no "
                             "shape and axistags with y and x in their lanes), so the size of the planes is not "
                             "known; params.canvas [height, width] gives it, the size of the paired raw's planes")
        if len(stated) > 1:
            raise ValueError(f"the images of one array must have one size, and {url} states {len(stated)} for "
                             f"the {len(members)} files matched. Bind the files of each size as one array, with "
                             "a params.images glob that matches only them (as the raw's); or give params.canvas, "
                             f"at least [{max(s[0] for s in stated)}, {max(s[1] for s in stated)}], the canvas "
                             "of a raw whose snippet centres images of differing size on one: each file's labels "
                             "then lie in the centre of a plane of that size. The sizes (height x width) and "
                             f"their files: {_by_size(members, sizes)}")
        size = stated[0]
    else:
        size = canvas
        over = [(m, s) for m, s in zip(members, sizes) if s is not None and (s[0] > size[0] or s[1] > size[1])]
        if over:
            raise ValueError(f"params.canvas {list(canvas)} is smaller than {len(over)} of the {len(members)} "
                             f"images matched, e.g. {over[0][0]!r} ({over[0][1][0]}x{over[0][1][1]}). Nothing is "
                             f"cropped: the canvas is at least [{max(s[0] for s in stated)}, "
                             f"{max(s[1] for s in stated)}], and the paired raw's. The sizes {url} states "
                             f"(height x width) and their files: {_by_size(members, sizes)}")
    # an image sits in the centre of its plane, as the canvas readers of the raw place it
    planes = [_Plane(member, lane, ((size[0] - s[0]) // 2, (size[1] - s[1]) // 2) if s is not None else (0, 0))
              for member, lane, s in zip(members, chosen, sizes)]
    # the pixel size is the array's when every matched file's lanes state the same one
    pixels = {lane.pixel_nm for member in members for lane in lanes if lane.names(member)}
    pixel = next(iter(pixels)) if len(pixels) == 1 else None
    names_ds = f.get(LABEL_NAMES)
    names = ([v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in names_ds[()]]
             if isinstance(names_ds, h5py.Dataset) and names_ds.ndim == 1 else [])
    return _Labels(f, planes, size, axes, names, access, {"y": pixel[0], "x": pixel[1]} if pixel else None)
