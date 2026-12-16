"""The brush labels of an ilastik Pixel Classification project (.ilp, an HDF5 file) that is a member of a zip, one
z plane per image file of the same zip, in the order of the files' names (zyx, 0 = not labelled), for a project
whose images differ in size: each image's labels lie in the centre of a canvas the binding gives.

ilastik keeps what a user painted as sparse blocks: `PixelClassification/LabelSets/labelsNNN` is the label set
of lane NNN (one lane per input image), and holds datasets `blockNNNN` whose `blockSlice` attribute, e.g.
'[345:506,252:504,0:1]', says where in the lane's image the block lies. The label image has the axes of the lane's
image and one channel: where the image has no channel axis (a grey 2D image, axistags y, x) the blocks and their
blockSlice carry one more, last, axis of length 1. A plane of this array is a lane's blocks written at those
places into zeros of the image's size, which the project states for every lane
(`Input Data/infos/laneNNNN/Raw Data/shape` and `axistags`), and that image placed unchanged in the centre of the
canvas: at row (height - h) // 2 and column (width - w) // 2, as the canvas readers of the images place them. The
values are the stored ones: 0 where nothing was painted, k for the k-th name of `PixelClassification/LabelNames`.

The planes follow the image files, not the lanes: `params.images` is a glob over the zip's members, the same
files in the same order (sorted by name) as the paired raw's, and each file is given the lane that names it, by
the last part of the lane's `filePath` or by its `nickname`. Nothing is taken from the order of the lanes.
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

NAME = "ilastik-pixel-labels-zip-canvas-krokicki-548"
INFOS = "Input Data/infos"
ROLE = "Raw Data"                                # the role whose image the labels are painted over
LABEL_SETS = "PixelClassification/LabelSets"
LABEL_NAMES = "PixelClassification/LabelNames"
LISTED = 40                                      # lanes, members, sizes or blocks named in an error
BLOCK_SLICE = re.compile(r"\[\s*\d+\s*:\s*\d+\s*(,\s*\d+\s*:\s*\d+\s*)*\]")
SQUARES = (64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536)
UNITS = {"nm": 1.0, "nanometer": 1.0, "um": 1e3, "µm": 1e3, "μm": 1e3, "micron": 1e3, "micrometer": 1e3,
         "mm": 1e6, "millimeter": 1e6}          # a lane's axis_units, as nm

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
        self.pixel_nm: tuple[float, float] | None = _pixel_nm(info)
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
        size = self.size()
        return (f"{self.name} (filePath {self.file_path!r}, nickname {self.nickname!r}, "
                f"{f'{size[0]}x{size[1]}' if size else 'no size stated'}, {n} label blocks)")

    def index(self) -> list[tuple[Box, str, h5py.Dataset]]:
        """The lane's blocks, each with its place in the image and its axes, checked: a block has the axes of the
        lane's image, or those and a last channel axis the image does not have; its `blockSlice` has one range per
        axis of the block, the dataset has that extent, lies inside the image and is the one plane 0:1 of every
        axis but y and x; and no two blocks cover the same pixel."""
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
            # the label image has one channel: ilastik gives an image without a channel axis one, at the end
            axes, extents = self.axes, self.image_shape
            if len(ranges) == len(axes) + 1 and "c" not in axes:
                axes, extents = axes + "c", (*extents, 1)
            if len(ranges) != len(axes) or ds.ndim != len(axes):
                raise ValueError(f"{where}: blockSlice {text!r} and the block's shape {list(ds.shape)} do not "
                                 f"both have one entry per axis of the lane's image (axes {self.axes!r}, shape "
                                 f"{list(self.image_shape)}), or one more for a channel axis the image lacks")
            for a, (lo, hi), n, extent in zip(axes, ranges, ds.shape, extents):
                inside = extent if a in "yx" else 1     # labels have one plane where the image has channels
                if not (0 <= lo < hi <= inside and hi - lo == n):
                    more = ("" if a in "yx" else "; a block is the one plane 0:1 of every axis but y and x: this "
                            "snippet reads labels painted on single 2D images, not on a volume or a time series")
                    raise ValueError(f"{where}: blockSlice {text!r} for a block of shape {list(ds.shape)} does "
                                     f"not fit the lane's image (axes {self.axes!r}, shape "
                                     f"{list(self.image_shape)}) along {a!r}{more}")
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
        """Write the lane's labels into `out`, whose corner is pixel (y0, x0) of the image (negative where `out`
        starts in the canvas around the image). Only the parts of the blocks that lie under `out` are read."""
        for (by0, by1, bx0, bx1), axes, ds in self.index():
            ya, yb = max(by0, y0), min(by1, y0 + out.shape[0])
            xa, xb = max(bx0, x0), min(bx1, x0 + out.shape[1])
            if ya >= yb or xa >= xb:
                continue
            part = ds[tuple(slice(ya - by0, yb - by0) if a == "y" else slice(xa - bx0, xb - bx0) if a == "x" else 0
                            for a in axes)]
            out[ya - y0:yb - y0, xa - x0:xb - x0] = part.T if axes.index("x") < axes.index("y") else part


Plane = tuple[str, _Lane | None, Size]           # the image file, the lane whose labels are its plane, its size


class _Labels:
    axes: str = "zyx"

    def __init__(self, f: h5py.File, planes: list[Plane], canvas: Size, names: list[str], access: str,
                 voxel: dict[str, float] | None) -> None:
        self._f, self._planes, self._names = f, planes, names
        self.shape: tuple[int, ...] = (len(planes), *canvas)
        kinds = [ds.dtype for _, lane, _ in planes if lane is not None for _, _, ds in lane.index()]
        self.dtype: np.dtype = np.dtype(np.result_type(*kinds)) if kinds else np.dtype(np.uint8)
        self.access: str = access
        self.voxel_size_nm: dict[str, float] | None = voxel

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        sel = tuple(region.get(a, slice(None)) for a in "yx")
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
        for s, n in zip(sel, self.shape[1:]):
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
        member, lane, (h, w) = self._planes[k]
        if lane is not None and out.size:
            top, left = (self.shape[1] - h) // 2, (self.shape[2] - w) // 2      # the image's corner on the canvas
            lane.paint(out, y0 - top, x0 - left)
            if self._names and int(out.max()) > len(self._names):
                raise ValueError(f"plane {k} ({member}, {lane.name}) holds the label value {int(out.max())}, but "
                                 f"the project names {len(self._names)} labels ({', '.join(self._names)}); 0 is "
                                 "not labelled and k is the k-th name")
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


def _tags(info: h5py.Group | None) -> list[dict] | None:
    """The entries of a lane's axistags (vigra's JSON), one per axis in storage order."""
    text = _text(info, "axistags")
    if text is None:
        return None
    try:
        tags = json.loads(text)["axes"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(tags, list) or not all(isinstance(t, dict) and isinstance(t.get("key"), str) for t in tags):
        return None
    return tags


def _axes(info: h5py.Group | None) -> str | None:
    """The image's axis keys in storage order, e.g. 'yx' or 'yxc'."""
    tags = _tags(info)
    if tags is None:
        return None
    keys = [t["key"] for t in tags]
    if not all(len(k) == 1 for k in keys) or len(set(keys)) != len(keys):
        return None
    return "".join(keys)


def _pixel_nm(info: h5py.Group | None) -> tuple[float, float] | None:
    """(y, x) pixel size in nm, where the lane states one: a positive `resolution` in its axistags (0 is vigra's
    'unknown') and a unit of length for the axis in its `axis_units` (JSON, e.g. {"y": "um", "x": "um"})."""
    tags, text = _tags(info), _text(info, "axis_units")
    if tags is None or text is None:
        return None
    try:
        units = json.loads(text)
    except ValueError:
        return None
    sizes: list[float] = []
    for axis in "yx":
        tag = next((t for t in tags if t["key"] == axis), None)
        unit = units.get(axis) if isinstance(units, dict) else None
        res = tag.get("resolution") if tag is not None else None
        if (isinstance(res, bool) or not isinstance(res, (int, float)) or not math.isfinite(res) or res <= 0
                or not isinstance(unit, str) or unit.strip() not in UNITS):
            return None
        sizes.append(float(res) * UNITS[unit.strip()])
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


def _assign(members: list[str], lanes: list[_Lane], url: str, glob: str) -> list[Plane]:
    """Each image file with the lane whose labels are its plane (None: the project has the image and no labels
    on it) and the image's size. A lane names a file by the last part of its filePath or by its nickname. Where
    labels depend on it the naming has to be unambiguous: a lane with labels names one file only, and a file has
    one lane with labels at most. Lanes without labels paint nothing, so which file they stand for changes no
    pixel; they only state the file's size, which the lanes that name a file must agree on."""
    offers = f"the project's lanes: {_listed([lane.describe() for lane in lanes])}"
    claims: dict[int, list[str]] = {}
    for member in members:
        for lane in lanes:
            if lane.names(member):
                claims.setdefault(lane.number, []).append(member)
    planes: list[Plane] = []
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
        # the file's size: its labelled lane's, else the one size the lanes that name it state
        sizes = {size for lane in (painted or named) if (size := lane.size()) is not None}
        if len(sizes) != 1:
            raise ValueError(f"the project {url} states {'no' if not sizes else 'more than one'} image size for "
                             f"{member!r}, so its plane cannot be placed; the lanes that name it: "
                             f"{_listed([lane.describe() for lane in painted or named])} (a size is the lane's "
                             "shape read through its axistags, which need y and x)")
        planes.append((member, painted[0] if painted else None, next(iter(sizes))))
    return planes


def _sizes(planes: list[Plane]) -> str:
    """What the images offer a canvas: each size with its number of files, how many fit each square, and the
    smallest canvas that holds them all."""
    by_size: dict[Size, list[str]] = {}
    for member, _, size in planes:
        by_size.setdefault(size, []).append(member.rsplit("/", 1)[-1])
    rows = [f"{h}x{w}: {len(names)} ({names[0]}{', ...' if len(names) > 1 else ''})"
            for (h, w), names in sorted(by_size.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    fits = []
    for s in SQUARES:
        n = sum(h <= s and w <= s for _, _, (h, w) in planes)
        if n:
            fits.append(f"{n} fit {s}x{s}")
        if n == len(planes):
            break
    H, W = max(h for _, _, (h, _) in planes), max(w for _, _, (_, w) in planes)
    return (f"the {len(planes)} images have these sizes, as the project states them (height x width: files): "
            f"{_listed(rows)}; {', '.join(fits)}; the smallest canvas that holds them all is canvas: [{H}, {W}]")


def _is_size(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in value))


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
    p = src.params
    glob, count, wanted = p.get("images"), p.get("count"), p.get("label_names")
    canvas, skip_larger, skip_fitting = p.get("canvas"), p.get("skip_larger", False), p.get("skip_fitting")
    for key, value in (("canvas", canvas), ("skip_fitting", skip_fitting)):
        if value is not None and not _is_size(value):
            raise ValueError(f"params.{key} must be [height, width], two positive whole numbers, got {value!r}")
    if not isinstance(skip_larger, bool):
        raise ValueError(f"params.skip_larger must be true or false, got {skip_larger!r}")
    if skip_larger and canvas is None:
        raise ValueError("params.skip_larger leaves out the images larger than params.canvas, which is not given")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 1):
        raise ValueError(f"params.count must be a positive whole number, got {count!r}")
    if wanted is not None and not (isinstance(wanted, list) and all(isinstance(n, str) for n in wanted)):
        raise ValueError(f"params.label_names must be a list of names, e.g. [Mitochondria, Background], got "
                         f"{wanted!r}")
    listing = [n for n in io.list(container) if not n.endswith("/")]
    if not isinstance(glob, str) or not glob:
        raise ValueError(f"params.images is needed: a glob over the member names of {container} that matches "
                         "the image files the project was painted on, the files of the paired raw (e.g. "
                         f"'folder/*.tif'); the zip's members: {_listed(listing)}")
    members = sorted(n for n in listing if fnmatchcase(n, glob))
    if not members:
        raise ValueError(f"params.images {glob!r} matches no member of {container}; its members: "
                         f"{_listed(listing)}")
    try:
        fh: BinaryIO = io.open(url)
        f, access = _hdf5(fh, url), "plane"
    except NeedsFetch:      # a deflated member: stage the project whole
        path: Path = io.fetch(url)
        f, access = _hdf5(path, url), "file"
    lanes = _lanes(f, url)

    # what the label values mean: the binding says it, and the project has to say the same
    names_ds = f.get(LABEL_NAMES)
    names = ([v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in names_ds[()]]
             if isinstance(names_ds, h5py.Dataset) and names_ds.ndim == 1 else [])
    stated = ", ".join(f"{k} = {n!r}" for k, n in enumerate(names, 1)) or "no names"
    if wanted is None:
        raise ValueError(f"params.label_names is needed: the names of the label values as the project states "
                         f"them, so that the binding says what each value is. {url} states, under "
                         f"'{LABEL_NAMES}': {stated} (0 is not labelled); give label_names: "
                         f"{json.dumps(names, ensure_ascii=False)}")
    if wanted != names:
        raise ValueError(f"params.label_names is {json.dumps(wanted, ensure_ascii=False)}, but {url} states, "
                         f"under '{LABEL_NAMES}': {stated} (0 is not labelled); give label_names: "
                         f"{json.dumps(names, ensure_ascii=False)}")

    found = _assign(members, lanes, url, glob)
    rest, left = found, ""      # `left`: what skip_fitting left out, for the errors below
    if skip_fitting is not None:
        rest = [q for q in found if q[2][0] > skip_fitting[0] or q[2][1] > skip_fitting[1]]
        left = (f"; of the {len(found)} images params.images matches, {len(found) - len(rest)} fit "
                f"params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]} and are left out")
        if not rest:
            raise ValueError(f"no image is left: all fit params.skip_fitting {skip_fitting[0]}x{skip_fitting[1]}; "
                             f"{_sizes(found)}")
    if canvas is None:
        if len({size for _, _, size in rest}) != 1:
            raise ValueError("params.canvas is needed, [height, width] of every plane, since the images differ in "
                             f"size: {_sizes(rest)}{left}. An image lies unchanged in the centre of its plane; "
                             "images larger than the canvas raise, or are left out with skip_larger: true. Give "
                             "the paired raw's canvas")
        canvas = list(rest[0][2])       # images of one size need no canvas: the planes are the images
    H, W = canvas
    larger = [q for q in rest if q[2][0] > H or q[2][1] > W]
    if larger and not skip_larger:
        raise ValueError(f"{len(larger)} of the images are larger than params.canvas {H}x{W}, e.g. "
                         f"{larger[0][0]!r} ({larger[0][2][0]}x{larger[0][2][1]}); {_sizes(rest)}{left}. Nothing "
                         "is cropped: give a canvas that holds them, or skip_larger: true to leave them out of "
                         "the array")
    planes = [q for q in rest if q[2][0] <= H and q[2][1] <= W]
    if not planes:
        raise ValueError(f"no image is left: all {len(larger)} are larger than params.canvas {H}x{W}; "
                         f"{_sizes(rest)}{left}")
    if count is not None and count != len(planes):
        raise ValueError(f"params.count is {count}, but params.images {glob!r} and the size params choose "
                         f"{len(planes)} images (of {len(found)} the glob matches): "
                         f"{_listed([member for member, _, _ in planes])}")
    # a pixel size only where the project states one for every image of the array and they agree; z is the
    # images' order and has no length
    pixels: list[tuple[float, float] | None] = []
    for member, lane, _ in planes:
        if lane is not None:
            lane.index()        # the blocks' places, checked before any plane is read
            pixels.append(lane.pixel_nm)
        else:       # no labels: the one pixel size the lanes that name the file state
            stated_nm = {n.pixel_nm for n in lanes if n.names(member)}
            pixels.append(next(iter(stated_nm)) if len(stated_nm) == 1 else None)
    voxel = None
    first = pixels[0]
    if first is not None and all(s is not None and math.isclose(s[0], first[0], rel_tol=1e-6)
                                 and math.isclose(s[1], first[1], rel_tol=1e-6) for s in pixels):
        voxel = {"y": first[0], "x": first[1]}
    return _Labels(f, planes, (H, W), names, access, voxel)
