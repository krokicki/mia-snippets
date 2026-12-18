"""OME-Zarr pyramids on zarr v3: sparse 0.6 written from a stage plan, read back (0.5 or 0.6) in tczyx order.
Along t a voxel is one frame: the axis has no unit, a scale of 1, and no level scales it."""
import itertools
import json
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import zarr
from zarr.core.sync import sync

from .api import Array
from .plan import StagePlan, level_start, patch_start, start_index
from .shard import ShardWriter, missing_chunks, shard_file, shard_shape

CANON = "tczyx"
UNIT_NM = {None: 1.0, "nanometer": 1.0, "nm": 1.0, "micrometer": 1e3, "um": 1e3, "µm": 1e3, "micron": 1e3,
           "millimeter": 1e6, "mm": 1e6}
WHOLE_PLANE_MAX = 1 << 28   # pixels of the largest plane of a plane-access array held at once (`reads_whole_planes`)
BOX_BYTES = 256 << 20        # bytes of the deepest box of planes asked of a reader in one read (`read_run`)
_BOXES: dict[int, tuple[Array, bool]] = {}   # per opened array: whether a box of planes reads as its planes do


class NotStaged(LookupError):
    """A sample's region leaves the staged level box or touches a chunk that was not staged; `keys` names them."""

    def __init__(self, keys: list[str], message: str):
        super().__init__(message)
        self.keys = keys


@dataclass(frozen=True)
class LevelInfo:
    path: str
    factor: int
    shape: tuple[int, ...]              # canonical axis order
    scale_nm: dict[str, float]          # every axis but c; along t in frames, 1
    translation_nm: dict[str, float]    # likewise; along t the first frame the level holds
    origin: dict[str, int]              # the level's box origin in raw index space, every axis but c; 0 when dense


@dataclass(frozen=True)
class LevelSource:
    """Where a level's voxels are read: the bound array, or one of the scales its reader offers (`scales.py`). One
    voxel of it covers `z` voxels of the bound array along z and `yx` along y and along x; `params` are the ones
    that opened a scale. A level read from a scale has the scale's factors, so nothing is left to reduce; one read
    from the bound array is reduced by its whole factor."""
    array: Array
    z: int = 1
    yx: int = 1
    params: dict | None = None


@dataclass(frozen=True)
class PyramidInfo:
    axes: str
    shape: tuple[int, ...]
    dtype: str
    levels: list[LevelInfo]


def block_mean(plane: np.ndarray, f: int) -> np.ndarray:
    """f×f block mean of a 2-D plane, remainder trimmed, rounded back to an integer dtype."""
    if f < 1:
        raise ValueError(f"factor must be >= 1, got {f}")
    if f == 1:
        return plane
    h, w = plane.shape[0] // f * f, plane.shape[1] // f * f
    mean = plane[:h, :w].reshape(h // f, f, w // f, f).mean(axis=(1, 3), dtype=np.float64)   # no float64 copy of the plane
    return (np.rint(mean) if np.issubdtype(plane.dtype, np.integer) else mean).astype(plane.dtype)


def stride(plane: np.ndarray, f: int) -> np.ndarray:
    """Nearest-neighbour downsample: one sample per f×f block (offset (f-1)//2), remainder trimmed."""
    if f < 1:
        raise ValueError(f"factor must be >= 1, got {f}")
    h, w = plane.shape[0] // f * f, plane.shape[1] // f * f
    o = (f - 1) // 2
    return plane[o:h:f, o:w:f]


def block_sum(plane: np.ndarray, f: int) -> np.ndarray:
    """f×f block sums of a 2-D plane as float64, remainder trimmed: one plane's part of a mean over several."""
    h, w = plane.shape[0] // f * f, plane.shape[1] // f * f
    return plane[:h, :w].reshape(h // f, f, w // f, f).sum(axis=(1, 3), dtype=np.float64)


def mean_of(sums: np.ndarray, voxels: int, dtype: np.dtype) -> np.ndarray:
    """The mean of `voxels` values per block from their summed `block_sum`s, rounded back to an integer dtype."""
    mean = sums / voxels
    return (np.rint(mean) if np.issubdtype(dtype, np.integer) else mean).astype(dtype)


def down_planes(planes: list[np.ndarray], f: int, kind: Literal["raw", "label"]) -> np.ndarray:
    """One plane of a level that scales z, from the `f` raw planes it covers: their f×f×f block mean for a raw (the
    planes summed in order, as the writer sums them), the nearest sample for a label (plane and offset (f-1)//2)."""
    if kind == "label":
        return stride(planes[(f - 1) // 2], f)
    total = block_sum(planes[0], f)
    for plane in planes[1:]:
        total = total + block_sum(plane, f)
    return mean_of(total, f * f * len(planes), planes[0].dtype)


def _canonical(axes: str) -> str:
    return "".join(a for a in CANON if a in axes)


def _axis_meta(axis: str) -> dict:
    if axis == "c":
        return {"name": "c", "type": "channel", "discrete": True}
    if axis == "t":
        return {"name": "t", "type": "time"}   # counted in frames: no unit
    return {"name": axis, "type": "space", "unit": "nanometer"}


def reads_whole_planes(array: Array) -> bool:
    """Whether what is needed of a plane of `array` is read at once and cut here: a plane-access array, where any box
    costs its plane, whose planes hold at most WHOLE_PLANE_MAX pixels. A stage reads the box that spans what its
    crops cover of the plane, the crop job the plane. A larger plane is read by region, whatever its access says, so it never has to fit in memory
    at once (a label painted from annotations on a whole-slide image)."""
    # ponytail: a source that decodes its whole plane on every region read pays that once per chunk past the limit
    size = dict(zip(array.axes, array.shape))
    return getattr(array, "access", None) == "plane" and size["y"] * size["x"] <= WHOLE_PLANE_MAX


def _read_yx(array: Array, outer: dict[str, int], rows: slice, cols: slice) -> np.ndarray:
    """The (y, x) block of `array` at the fixed `outer` (t, c, z) indices, whichever order the source keeps y and
    x in."""
    size = dict(zip(array.axes, array.shape))
    extent = {"y": len(range(size["y"])[rows]), "x": len(range(size["x"])[cols])}
    plane_axes = [a for a in array.axes if a in "yx"]
    block = np.asarray(array.read(outer | {"y": rows, "x": cols})).reshape(extent[plane_axes[0]], extent[plane_axes[1]])
    return block.T if plane_axes == ["x", "y"] else block


def _read_zyx(array: Array, outer: dict[str, int], planes: range, rows: slice, cols: slice) -> np.ndarray:
    """The (z, y, x) box of `array` over `planes` at the fixed `outer` (t, c) indices, whichever order the source
    keeps the three axes in."""
    size = dict(zip(array.axes, array.shape))
    extent = {"z": len(planes), "y": len(range(size["y"])[rows]), "x": len(range(size["x"])[cols])}
    order = [a for a in array.axes if a in "zyx"]
    along = slice(planes.start, planes.stop, None if planes.step == 1 else planes.step)
    box = np.asarray(array.read(outer | {"z": along, "y": rows, "x": cols}))
    return box.reshape([extent[a] for a in order]).transpose([order.index(a) for a in "zyx"])


def read_run(array: Array, outer: dict[str, int], planes: range, rows: slice, cols: slice, *,
             ramp: bool = False) -> Iterator[np.ndarray]:
    """The (y, x) blocks of `array` on the z `planes` (a range, with the step of a level that keeps one plane in
    several) at the fixed `outer` (t, c) indices, in order: one frame, never a range of them. They are asked for
    as boxes of planes, at most BOX_BYTES
    each, so that a reader decodes what lies under a box once and not again for each plane; a box is read when its
    first plane is wanted. With `ramp` the boxes start one plane deep and double, for a test that may be settled
    by the first plane. No reader was written against a harness that asks for a range of z, so the first box of
    an array is compared with its first and last plane read alone: a reader whose box differs, or that refuses a
    range, is read a plane at a time from then on."""
    size = dict(zip(array.axes, array.shape))
    plane_bytes = len(range(size["y"])[rows]) * len(range(size["x"])[cols]) * np.dtype(array.dtype).itemsize
    most = max(1, BOX_BYTES // max(plane_bytes, 1))
    at, deep = 0, 1 if ramp else most
    while at < len(planes):
        run = planes[at:at + deep]
        at, deep = at + len(run), min(deep * 2, most)
        box = None
        if len(run) > 1 and _BOXES.get(id(array), (array, True))[1]:
            try:
                box = _read_zyx(array, outer, run, rows, cols)
            except (IndexError, KeyError, NotImplementedError, TypeError, ValueError):
                pass                # a reader that takes no range of z, or answers one with another shape
            if box is None or id(array) not in _BOXES:
                same = box is not None and all(
                    np.array_equal(box[k], _read_yx(array, outer | {"z": run[k]}, rows, cols), equal_nan=True)
                    for k in (0, -1))
                _BOXES[id(array)] = (array, same)
                if not same:
                    print(f"harness: {type(array).__module__} reads planes {run} as a box other than plane by plane; "
                          "it is read a plane at a time", file=sys.stderr)
                    box = None
        yield from box if box is not None else (_read_yx(array, outer | {"z": z}, rows, cols) for z in run)


def stored_parts(thick: int, kind: str) -> list[int]:
    """Which of the `thick` raw planes a stored plane is made from: all of them for a raw level that scales z (their
    mean), the middle one for a label level (nearest sample)."""
    return list(range(thick)) if kind == "raw" else [(thick - 1) // 2]


def chunk_cut(plan: StagePlan, i: int, cy: int, cx: int, part: tuple[int, int, int, int],
              per: int = 1) -> tuple[slice, slice, slice, slice]:
    """One part of the chunk (cy, cx) of level `i` (`LevelPlan.covered`): its rows and columns inside the chunk,
    and the rows and columns it is made from, in the index space of a source whose voxel covers `per` raw ones
    along y and x (`LevelSource.yx`; the raw array's own at 1)."""
    level, factor, patch = plan.levels[i], plan.levels[i].factor, plan.patch
    y0, y1, x0, x1 = part
    return (slice(y0 - cy * patch, y1 - cy * patch), slice(x0 - cx * patch, x1 - cx * patch),
            slice((level.origin["y"] + y0 * factor) // per, (level.origin["y"] + y1 * factor) // per),
            slice((level.origin["x"] + x0 * factor) // per, (level.origin["x"] + x1 * factor) // per))


def chunk_blocks(array: Array, plan: StagePlan, axes: str, channels: int, kind: str,
                 only: frozenset[int | None] | None = None, sources: list[LevelSource] | None = None,
                 ) -> Iterator[tuple[int, tuple[int, ...], int, int, int, tuple[int, int, int, int], np.ndarray]]:
    """Every part of every chunk of every level of `plan` (`LevelPlan.covered`) with the source blocks it is made
    from, one per source plane a stored plane is made from (`stored_parts`): (level index, stored (t, c, z) plane,
    chunk row, chunk column, plane of the stored plane, part, block). A level is read from its entry of `sources`
    (one per level; `array` itself without them), in that source's index space: the blocks of a scale are the
    level's voxels, those of the array what the level's factor reduces. The source planes of a stored plane's
    part come in order, and the reads of one frame before those of the next: a reader is asked for one frame at a
    time. These reads are what writing the plan reads, and no voxel is asked for that no sample covers, except by
    an array read by whole planes (`reads_whole_planes`, which every level is then read from): it is read once
    per raw plane, the box that spans every part on the plane. Along z the planes of a part are asked for as boxes
    (`read_run`); any other reader is asked per part. With `only`, the reads of those raw (frame, z plane) pairs
    alone, None where the array lacks the axis."""
    sources = sources or [LevelSource(array)] * len(plan.levels)
    outer = [a for a in axes if a in "tcz"]
    todo: dict[tuple[int, ...], list[tuple[int, tuple[int, ...], int, int, int, tuple[int, int, int, int]]]]
    todo = defaultdict(list)
    for i, level in enumerate(plan.levels):
        thick = (level.factor if "z" in plan.scaled else 1) // sources[i].z   # source planes per stored plane
        for chunk, parts in level.covered.items():
            at = dict(zip(axes, chunk))
            frame = level.origin["t"] + at["t"] if "t" in at else None
            for channel, part in itertools.product(range(channels), stored_parts(thick, kind)):
                plane = level.origin["z"] // sources[i].z + at["z"] * thick + part if "z" in at else None
                if only is not None and (frame, plane) not in only:
                    continue
                stored = tuple(channel if a == "c" else at[a] for a in outer)
                raw = tuple(channel if a == "c" else frame if a == "t" else plane for a in outer)
                todo[raw] += [(i, stored, at["y"], at["x"], part, box) for box in parts]
    if "z" in outer and not reads_whole_planes(array):
        columns: dict[tuple, list[tuple[int, tuple[int, ...], int]]] = defaultdict(list)
        for raw, chunks in todo.items():
            at = dict(zip(outer, raw))
            for i, stored, cy, cx, part, box in chunks:
                columns[(at.get("t", 0), i, cy, cx, at.get("c", 0), box)].append((at["z"], stored, part))
        for (frame, i, cy, cx, channel, box), planes in sorted(columns.items()):
            *_, rows, cols = chunk_cut(plan, i, cy, cx, box, sources[i].yx)
            step = 1 if kind == "raw" or "z" not in plan.scaled else plan.levels[i].factor // sources[i].z
            fixed = ({"t": frame} if "t" in outer else {}) | ({"c": channel} if "c" in outer else {})
            numbered = enumerate(sorted(planes))    # runs of planes `step` apart
            for _, run in itertools.groupby(numbered, lambda item: item[1][0] - item[0] * step):
                run = [plane for _, plane in run]
                blocks = read_run(sources[i].array, fixed, range(run[0][0], run[-1][0] + 1, step), rows, cols)
                for (_, stored, part), block in zip(run, blocks, strict=True):
                    yield i, stored, cy, cx, part, box, block
        return
    for raw in sorted(todo):
        region = dict(zip(outer, raw))
        plane = None
        if reads_whole_planes(array):   # one read of the plane: the box that spans its parts, all it needs
            cuts = [chunk_cut(plan, i, cy, cx, box) for i, _, cy, cx, _, box in todo[raw]]
            top, left = min(rows.start for *_, rows, _ in cuts), min(cols.start for *_, cols in cuts)
            plane = _read_yx(array, region, slice(top, max(rows.stop for *_, rows, _ in cuts)),
                             slice(left, max(cols.stop for *_, cols in cuts)))
        for i, stored, cy, cx, part, box in sorted(todo[raw]):
            *_, rows, cols = chunk_cut(plan, i, cy, cx, box, sources[i].yx)
            yield i, stored, cy, cx, part, box, (
                plane[rows.start - top:rows.stop - top, cols.start - left:cols.stop - left] if plane is not None
                else _read_yx(sources[i].array, region, rows, cols))


def write_pyramid(array: Array, out: Path, *, plan: StagePlan, voxel_size_nm: dict[str, float],
                  kind: Literal["raw", "label"], coordinate_system: str, mia: dict,
                  downsampling_metadata: dict, sources: list[LevelSource] | None = None) -> PyramidInfo:
    """Write the chunks `plan` names, and no others, of `array` as a sparse OME-Zarr 0.6 multiscale group at `out`.
    A chunk holds the source in the parts of it that samples cover (`LevelPlan.covered`) and the fill value beside
    them: what no sample covers is neither read nor stored.

    Each level holds its plan's box (origin in raw index space). Levels scale y and x, and z when the plan says so
    (`plan.scaled`, a deep rule's): a plane of such a level is built from `factor` raw planes. Raw levels are block
    means, label levels nearest samples. No level scales t: a level's box holds the same frames at every level.
    Chunks are one plane of one frame of patch×patch, kept in shards that are written by
    appending (`shard.py`), and written even when all zero, so a chunk that its shard's index does not hold always
    means "not planned". The half-pixel translation per level follows the lead's crops.

    Only the raw planes a stored plane is made from are read: all `factor` of them for a raw level that scales z,
    the middle one for a label level. The reads are `chunk_blocks`': along z the planes of a part are asked for
    as boxes (`read_run`); of an array read by whole planes (`reads_whole_planes`) each plane is one read of the
    box that spans its parts.

    With `sources` (one per level) a level whose entry names a scale of the source holds the scale's voxels as
    they are; a level whose entry is the array is reduced from it.
    """
    sources = sources or [LevelSource(array)] * len(plan.levels)
    axes = _canonical(array.axes)
    size = dict(zip(array.axes, array.shape))
    voxel_size_nm = {**voxel_size_nm, "t": 1.0}   # along t a voxel is a frame
    missing = [a for a in axes if a != "c" and a not in voxel_size_nm]
    if missing:
        raise ValueError(f"voxel size unknown for axes {missing}")
    # by its type string: numpy's `longlong` prints as int64 but is a dtype class zarr has no data type for
    dtype = np.dtype(np.dtype(array.dtype).str)
    if kind == "label" and dtype == np.bool_:
        dtype = np.dtype(np.uint8)
    elif kind == "label" and not np.issubdtype(dtype, np.integer):
        raise ValueError(f"label dtype {dtype} is not an integer type")
    channels = size.get("c", 1)
    patch = plan.patch
    outer = [a for a in axes if a in "tcz"]
    down = block_mean if kind == "raw" else stride
    group = zarr.open_group(Path(out), mode="w", zarr_format=3)
    infos, writers = [], []
    for i, level in enumerate(plan.levels):
        factor = level.factor
        shape = tuple(channels if a == "c" else n for a, n in zip(axes, level.shape))
        chunks = tuple(1 if a in "tcz" else patch for a in axes)
        created = group.create_array(name=f"s{i}", shape=shape, chunks=chunks, shards=shard_shape(axes, shape, chunks),
                                     dtype=dtype, compressors=zarr.codecs.ZstdCodec(level=0))
        writers.append(ShardWriter(Path(out) / f"s{i}", created))
        scale = {a: voxel_size_nm[a] * (factor if a in plan.scaled else 1) for a in axes if a != "c"}
        translation = {a: (level.origin[a] + ((factor - 1) / 2 if a in plan.scaled else 0)) * voxel_size_nm[a]
                       for a in axes if a != "c"}
        infos.append(LevelInfo(f"s{i}", factor, shape, scale, translation, dict(level.origin)))
    sums: dict[tuple, np.ndarray] = {}   # block sums of the stored planes whose raw planes are not all read yet
    filling: dict[tuple, tuple[np.ndarray, list[int]]] = {}   # the chunks not all of whose parts are in: parts owed

    def put(i: int, stored: tuple[int, ...], cy: int, cx: int, box: tuple[int, int, int, int],
            values: np.ndarray) -> None:
        """Put one part into its chunk, and write the chunk once its last part is in."""
        key = (i, stored, cy, cx)   # with `stored`, the chunk's place in the grid: one plane of one channel of one frame
        if key not in filling:
            level, where = plan.levels[i], dict(zip(outer, stored)) | {"c": 0, "y": cy, "x": cx}
            ny, nx = level.shape[-2:]
            chunk = np.full((min(patch, ny - cy * patch), min(patch, nx - cx * patch)), writers[i].fill, dtype)
            filling[key] = (chunk, [len(level.covered[tuple(where[a] for a in axes)])])
        chunk, owed = filling[key]
        rows, cols, *_ = chunk_cut(plan, i, cy, cx, box)
        chunk[rows, cols] = values
        owed[0] -= 1
        if not owed[0]:
            writers[i].write(stored + (cy, cx), filling.pop(key)[0][(None,) * len(stored)])

    for i, stored, cy, cx, part, box, block in chunk_blocks(array, plan, axes, channels, kind, sources=sources):
        factor = plan.levels[i].factor // sources[i].yx   # 1 for a scale: its voxels are the level's
        thick = (plan.levels[i].factor if "z" in plan.scaled else 1) // sources[i].z   # source planes per stored plane
        if thick == 1 or kind == "label":
            put(i, stored, cy, cx, box, down(block, factor))
        else:   # the raw planes of a stored plane come in order: sum them, the mean is the part
            key = (i, stored, cy, cx, box)
            sums[key] = block_sum(block, factor) if part == 0 else sums[key] + block_sum(block, factor)
            if part == thick - 1:
                put(i, stored, cy, cx, box, mean_of(sums.pop(key), factor * factor * thick, block.dtype))
    for writer in writers:
        writer.close()
    datasets = [{"path": info.path, "coordinateTransformations": [{
        "type": "sequence", "input": {"path": info.path}, "output": {"name": coordinate_system},
        "transformations": [{"type": "scale", "scale": [1.0 if a == "c" else info.scale_nm[a] for a in axes]},
                            {"type": "translation",
                             "translation": [0.0 if a == "c" else info.translation_nm[a] for a in axes]}]}]}
        for info in infos]
    ome: dict = {"version": "0.6", "multiscales": [{
        "name": mia.get("label_key", kind), "type": "mean" if kind == "raw" else "nearest",
        "metadata": downsampling_metadata,
        "coordinateSystems": [{"name": coordinate_system, "axes": [_axis_meta(a) for a in axes]}],
        "datasets": datasets}]}
    if kind == "label":
        ome["image-label"] = {"source": {"image": "../../raw"}}
        if mia.get("segmentation_type") == "binary":
            ome["image-label"]["colors"] = [{"label-value": 0, "rgba": [0, 0, 0, 0]},
                                            {"label-value": 1, "rgba": [255, 255, 255, 255]}]
    group.attrs["ome"] = ome
    group.attrs["mia"] = mia
    return PyramidInfo(axes, tuple(size[a] for a in axes), dtype.name, infos)


def write_volume_groups(vdir: Path, labels: list[str], mia_summary: dict, extra: dict | None = None) -> None:
    """Make `vdir` one OME-Zarr 0.6 image: the root group's `multiscales` is raw's with paths under raw/, and with
    labels the root lists them and `labels/` is the spec's labels group. The arrays and the raw/label groups are
    untouched."""
    raw = json.loads((vdir / "raw" / "zarr.json").read_text())["attributes"]["ome"]["multiscales"][0]
    datasets = [{"path": f"raw/{d['path']}",
                 "coordinateTransformations": [{**t, "input": {"path": f"raw/{d['path']}"}}
                                               for t in d["coordinateTransformations"]]}
                for d in raw["datasets"]]
    ome: dict = {"version": "0.6", "multiscales": [{**raw, "datasets": datasets}]}
    if labels:
        ome["labels"] = list(labels)
        _write_group(vdir / "labels", {"ome": {"version": "0.6", "labels": list(labels)}})
    _write_group(vdir, {"ome": ome, "mia": mia_summary, **(extra or {})})


def _write_group(path: Path, attributes: dict) -> None:
    (path / "zarr.json").write_text(json.dumps({"zarr_format": 3, "node_type": "group", "attributes": attributes}, indent=1))


class Pyramid:
    """An NGFF multiscale group (0.5 or 0.6) opened for reading; regions are addressed and returned in canonical
    axis order, in array indices of the level's (possibly sparse) box."""

    def __init__(self, path: Path):
        self.path = Path(path)
        group = zarr.open_group(self.path, mode="r")
        self.attrs = dict(group.attrs)
        mia = self.attrs.get("mia") or {}
        ms = (self.attrs.get("ome") or self.attrs)["multiscales"][0]
        axes_meta = ms["axes"] if "axes" in ms else ms["coordinateSystems"][0]["axes"]   # 0.5, else 0.6
        self.storage_axes = [a["name"] for a in axes_meta]
        if any(a not in CANON for a in self.storage_axes):
            raise ValueError(f"unsupported axes {self.storage_axes}; only {CANON} are served")
        self.axes = _canonical("".join(self.storage_axes))
        self._perm = [self.storage_axes.index(a) for a in self.axes]   # storage position of each canonical axis
        units = {a["name"]: 1.0 if a["name"] == "t" else UNIT_NM[a.get("unit")] for a in axes_meta if a["name"] != "c"}
        self._arrays, transforms = [], []
        for ds in ms["datasets"]:
            scale = translation = None
            # 0.6 nests scale and translation in a sequence; 0.5 lists them bare
            for t in (u for t in ds["coordinateTransformations"] for u in t.get("transformations", [t])):
                if t["type"] == "scale":
                    scale = t["scale"]
                elif t["type"] == "translation":
                    translation = t["translation"]
                elif t["type"] == "identity":
                    scale = scale or [1.0] * len(self.storage_axes)
            if scale is None:
                raise ValueError(f"{ds['path']}: no scale transformation")
            translation = translation or [0.0] * len(scale)
            transforms.append(({a: scale[i] * units[a] for i, a in enumerate(self.storage_axes) if a != "c"},
                               {a: translation[i] * units[a] for i, a in enumerate(self.storage_axes) if a != "c"}))
            self._arrays.append(group[ds["path"]])
        finest = tuple(self._arrays[0].shape[i] for i in self._perm)
        geometry, voxel = mia.get("geometry") or {}, mia.get("voxel_size") or {}
        self.sparse = "plan" in mia
        self.raw_shape: dict[str, int] = (dict(zip(geometry["axes"], geometry["raw_shape"])) if "raw_shape" in geometry
                                          else dict(zip(self.axes, finest)))
        self.voxel_nm: dict[str, float] = {a: float(voxel[a]["nm"]) if a in voxel else transforms[0][0][a]
                                           for a in self.axes if a != "c"}
        self.levels = []
        for ds, arr, (scale_nm, shift_nm) in zip(ms["datasets"], self._arrays, transforms):
            factor = int(round(scale_nm["x"] / self.voxel_nm["x"]))
            # only a sparse artifact's translation carries a box origin; a dense or foreign one (ome-zarr-py writes
            # scale only) addresses its whole array from 0
            # a level's step along an axis: raw voxels per voxel, the factor where the level scales the axis
            steps = {a: int(round(scale_nm[a] / self.voxel_nm[a])) for a in scale_nm}
            origin = ({a: int(round(shift_nm[a] / self.voxel_nm[a] - (steps[a] - 1) / 2)) for a in scale_nm}
                      if self.sparse else {a: 0 for a in scale_nm})
            self.levels.append(LevelInfo(ds["path"], factor, tuple(arr.shape[i] for i in self._perm), scale_nm,
                                         shift_nm, origin))
        self.dtype = self._arrays[0].dtype

    def read(self, level: int, region: dict) -> np.ndarray:
        index = tuple(region.get(a, slice(None)) for a in self.storage_axes)
        data = np.asarray(self._arrays[level][index])
        kept = [a for a, i in zip(self.storage_axes, index) if isinstance(i, slice)]
        order = [kept.index(a) for a in self.axes if a in kept]
        return data.transpose(order) if order != list(range(len(order))) else data

    def step(self, level: int, axis: str) -> int:
        """Raw voxels per voxel of `level` along `axis`: its factor where the level scales the axis, else 1."""
        return int(round(self.levels[level].scale_nm[axis] / self.voxel_nm[axis]))

    def locate(self, level: int, sample: dict) -> dict:
        """The array region of a sample descriptor at `level`: a slice along y and x and along each axis the sample
        has a `size` along, an index along an axis its `plane` names ({"z": int, "y": slice, "x": slice} for a
        plane crop, with {"t": int} for one frame of a series). `centre_nm` holds the axes of space: along t a
        sample is placed by its `starts` alone.

        Sparse: along an axis the sample is placed on, the start the plan gave it less the box origin: the one
        its `starts` names for the level, the integers the writer placed it by, so that the region is what the
        sample covers and holds no fill. A descriptor without them is placed as the planner placed it: the
        coarsest level by `start_index` about the centre, a finer one by `level_start` inside the raw voxels the
        coarsest covers. NotStaged when the region leaves the box or touches a chunk that was not staged: one
        that the index of its shard does not hold (one read of an index per shard the region touches; a shard with
        no file or no complete index holds none), or, in an array that declares no shards, one with no file. Dense
        or foreign: the pre-0.6 rule, the level's
        own transform inverted and clamped to the array, z the level-0 plane divided by the level's z factor; never
        NotStaged for a missing chunk (all-zero ones may be legitimately absent)."""
        info = self.levels[level]
        size = dict(zip(self.axes, info.shape))
        patch, plane, deep = int(sample["patch"]), sample.get("plane") or {}, sample.get("size") or {}
        placed = [a for a in self.axes if a in "yx" or a in deep]
        centres = dict(zip([a for a in placed if a != "t"], sample["centre_nm"]))
        named = (sample.get("starts") or {}).get(str(info.factor))
        named = named if isinstance(named, list) and len(named) == len(placed) else None
        region: dict = {}
        for axis in placed if self.sparse else "yx":
            voxels = patch if axis in "yx" else int(deep[axis])
            if self.sparse and named is not None:
                start = int(named[placed.index(axis)]) - info.origin[axis] // self.step(level, axis)
            elif self.sparse and axis == "t":
                raise NotStaged([], f"{info.path}: the sample names no start along t at this level")
            elif self.sparse:
                coarsest = max(self.step(i, axis) for i in range(len(self.levels)))
                first = coarsest * start_index(centres[axis], self.voxel_nm[axis], coarsest, voxels,
                                               self.raw_shape[axis])
                start = level_start(first, voxels * coarsest, self.step(level, axis), voxels, self.raw_shape[axis],
                                    centres[axis] / self.voxel_nm[axis])
                if start is None:
                    raise NotStaged([], f"{info.path}: the sample has no start along {axis} at this level")
                start -= info.origin[axis] // self.step(level, axis)
            else:
                start = patch_start(centres[axis], info.scale_nm[axis], info.translation_nm[axis], voxels, size[axis])
            region[axis] = slice(start, start + voxels)
        for axis in "tz":   # the frame and the plane of a sample that is one voxel there
            if axis not in self.axes or axis in region:
                continue
            if self.sparse:
                region[axis] = int(plane.get(axis, 0)) - info.origin[axis]
            else:
                thick = info.scale_nm[axis] / self.levels[0].scale_nm[axis]
                region[axis] = min(int(plane.get(axis, 0) // thick), size[axis] - 1)
        spans = {"c": (0, size.get("c", 1))}
        for axis, index in region.items():
            spans[axis] = (index.start, index.stop) if isinstance(index, slice) else (index, index + 1)
        arr = self._arrays[level]
        chunk = dict(zip(self.storage_axes, arr.chunks))
        touched = list(itertools.product(
            *(range(spans[a][0] // chunk[a], (spans[a][1] - 1) // chunk[a] + 1) for a in self.storage_axes)))
        keys = [arr.metadata.chunk_key_encoding.encode_chunk_key(coords) for coords in touched]
        outside = [f"{a}={lo}" for a, (lo, hi) in spans.items() if a != "c" and not 0 <= lo <= size[a] - (hi - lo)]
        if outside:
            raise NotStaged(keys, f"{info.path}: region {', '.join(outside)} is outside the staged box {info.shape}")
        if not self.sparse:
            return region
        if arr.shards is None:   # a file per chunk
            absent = [key for key in keys if not sync(arr.store.exists(f"{arr.path}/{key}"))]
            if absent:
                raise NotStaged(absent, f"{info.path}: chunks {absent} were not staged")
            return region
        count = tuple(shard // inner for shard, inner in zip(arr.shards, arr.chunks))
        missing = set(missing_chunks(self.path / info.path, count, touched))
        if missing:
            absent = [key for key, at in zip(keys, touched) if at in missing]
            files = sorted({shard_file(Path(info.path), tuple(i // n for i, n in zip(at, count))).as_posix()
                            for at in missing})
            raise NotStaged(absent, f"{info.path}: chunks {absent} were not staged: not in the index of {files}")
        return region

    def raw_index_box(self, level: int, region: dict) -> dict[str, tuple[int, int]]:
        """The region as half-open boxes in raw index space: each axis scaled by the level's step along it, an
        index one voxel."""
        info = self.levels[level]
        box = {}
        for axis, index in region.items():
            step = self.step(level, axis)
            low, high = (index.start, index.stop) if isinstance(index, slice) else (index, index + 1)
            box[axis] = (info.origin[axis] + low * step, info.origin[axis] + high * step)
        return box


def open_pyramid(path: Path) -> Pyramid:
    return Pyramid(path)
