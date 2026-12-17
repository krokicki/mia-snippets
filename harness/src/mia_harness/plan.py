"""Sparse staging plan: a plan rule plus a volume's real shape become a finite, deterministic list of samples."""
import dataclasses
import hashlib
import itertools
import json
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path



@dataclass(frozen=True)
class PlanRule:
    """What to sample: patch size, pyramid levels, sample counts per split, the split, the channel recipe, the
    filters a sample must pass (`{"name", **parameters}` each, in name order; see `filters.py`), the crop's size
    along the axes other than y and x (`{"t": 8, "z": 32}`; an axis it leaves out is one voxel) and the raws whose
    crops are gathered on units chosen at random, by their indices: `gather` the raws a read of costs its plane,
    `gather_frames` those a read of costs its frame."""
    seed: int
    patch: int
    levels: tuple[int, ...]
    samples: dict[str, int]
    split: dict
    channel_recipe: dict | None
    filters: tuple[dict, ...] = ()
    size: dict[str, int] = field(default_factory=dict)
    gather: tuple[int, ...] = ()
    gather_frames: tuple[int, ...] = ()

    def document(self) -> dict:
        """The rule as the worker wrote it: `filters`, `size`, `gather` and `gather_frames` are there only when
        the rule has some."""
        document = dataclasses.asdict(self)
        document["filters"], document["gather"] = list(self.filters), list(self.gather)
        document["gather_frames"] = list(self.gather_frames)
        for key in ("filters", "size", "gather", "gather_frames"):
            if not document[key]:
                del document[key]
        return document

    def digest(self) -> str:
        """sha256 hex of the rule's canonical JSON; equal rules give equal digests."""
        canonical = json.dumps(self.document(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class PlanInput:
    """The contents of plan-rule.json: the rule and the artifact block inputs only the worker knows."""
    rule: PlanRule
    artifact_id: str
    levels_key: str
    harness_commit: str = ""
    env_digest: str = ""       # sha256 of the harness pixi.lock


def load_plan(path: Path) -> PlanInput:
    """Read plan-rule.json: {"artifact_id", "levels_key", "harness_commit"?, "env_digest"?,
    "rule": {seed, patch, levels, samples, split, channel_recipe, filters?, size?, gather?, gather_frames?}}."""
    document = json.loads(Path(path).read_text())
    rule = dict(document["rule"])
    return PlanInput(rule=PlanRule(**{**rule, "levels": tuple(rule["levels"]),
                                      "filters": tuple(rule.get("filters", ())),
                                      "gather": tuple(rule.get("gather", ())),
                                      "gather_frames": tuple(rule.get("gather_frames", ())),
                                      "size": {axis: int(n) for axis, n in rule.get("size", {}).items() if n > 1}}),
                     artifact_id=document["artifact_id"], levels_key=document["levels_key"],
                     harness_commit=document.get("harness_commit", ""), env_digest=document.get("env_digest", ""))


def split_counts(n: int, fractions: dict[str, float]) -> dict[str, int]:
    """Largest-remainder apportionment of `n` keys; ties go to the earlier split in the order given."""
    exact = {name: n * fraction for name, fraction in fractions.items()}
    counts = {name: int(value) for name, value in exact.items()}
    remainders = sorted(fractions, key=lambda name: -(exact[name] - counts[name]))
    for name in remainders[: n - sum(counts.values())]:
        counts[name] += 1
    return counts


def crop_shape(rule: PlanRule, axes: str) -> dict[str, int]:
    """Voxels of a crop along each axis of the volume but c: the patch along y and x, the rule's size along the
    others, one voxel where it names none. A size along an axis the volume lacks is an error."""
    lacking = [axis for axis, n in rule.size.items() if n > 1 and axis not in axes]
    if lacking:
        raise ValueError(f"the rule has a size along {lacking}, which the volume (axes {axes}) lacks")
    return {axis: rule.patch if axis in "yx" else int(rule.size.get(axis, 1)) for axis in axes if axis != "c"}


def scaled_axes(rule: PlanRule, axes: str) -> str:
    """The axes a level scales: y and x, and z when the crop is more than one voxel along it. Never time."""
    return "".join(axis for axis in axes if axis in "yx" or (axis == "z" and rule.size.get("z", 1) > 1))


def footprint(rule: PlanRule, axes: str) -> dict[str, int]:
    """Raw voxels the coarsest level of a crop covers along each axis but c: its size times the coarsest factor
    along a scaled axis, its size along the others."""
    scaled, coarsest = scaled_axes(rule, axes), max(rule.levels)
    return {axis: n * (coarsest if axis in scaled else 1) for axis, n in crop_shape(rule, axes).items()}


def split_ranges(volume_id: str, extents: dict[str, int], footprints: dict[str, int],
                 split: dict) -> tuple[str, dict[str, tuple[int, int]]]:
    """The one cut of a volume: the axis it is cut along and each split's half-open range of raw indices along it;
    byte for byte mia_buffers.register._split_ranges (both repos pin its output).

    The axis is the one that holds the most whole footprints, of equal ones the first of t, z, y, x. Its footprints
    are shared by largest remainder, a split left with none takes one from the largest, and what is left after the
    last whole footprint joins the last range; the order of the ranges along the axis is shuffled by the volume's
    seed. A volume with fewer footprints than splits goes whole to one split, picked by fraction; under `holdout`
    it is test. Splits are taken in the order of their names wherever order decides, so the order a definition
    writes its fractions in changes nothing. A volume that holds no footprint has empty ranges."""
    names = sorted(split["fractions"])
    fractions = {name: split["fractions"][name] for name in names}
    axis = max((a for a in "tzyx" if a in extents), key=lambda a: extents[a] // footprints[a])
    extent, held = extents[axis], extents[axis] // footprints[axis]
    whole = {name: (0, 0) for name in names}
    if not all(extents[a] >= footprints[a] for a in extents):
        return axis, whole
    if split["policy"] == "holdout":
        return axis, {name: (0, extent) if name == "test" else (0, 0) for name in names}
    rng = random.Random(f"{split['seed']}:{volume_id}")
    live = [name for name in names if fractions[name] > 0]
    if held < len(live):
        return axis, whole | {rng.choices(names, weights=[fractions[name] for name in names])[0]: (0, extent)}
    counts = split_counts(held, fractions)
    for name in live:
        if not counts[name]:
            counts[max(counts, key=lambda other: counts[other])] -= 1
            counts[name] = 1
    order = [name for name in names if counts[name]]
    rng.shuffle(order)
    out, low = dict(whole), 0
    for name in order:
        high = extent if name == order[-1] else low + counts[name] * footprints[axis]
        out[name], low = (low, high), high
    return axis, out


def patch_start(centre_nm: float, scale: float, shift: float, patch: int, n: int) -> int:
    """First index of a patch centred on centre_nm on a level grid of n voxels (scale and shift in nm), clamped."""
    if n < patch:
        raise ValueError(f"patch {patch} is larger than the level's extent {n}")
    return int(min(max(round((centre_nm - shift) / scale - patch / 2), 0), n - patch))


def start_index(centre_nm: float, voxel_nm: float, factor: int, patch: int, extent_raw: int) -> int:
    """First index of a patch centred on centre_nm at a level `factor` times coarser than raw."""
    return patch_start(centre_nm, factor * voxel_nm, (factor - 1) / 2 * voxel_nm, patch, extent_raw // factor)


def level_start(first: int, covered: int, factor: int, size: int, extent_raw: int,
                centre: float | None = None) -> int | None:
    """Where a crop of `size` voxels starts on the grid of a level `factor` times coarser than raw, along an axis
    the level scales, given the raw voxels [first, first + covered) its coarsest level covers: `start_index` about
    `centre` (in raw voxels; their middle when none is given, which is where the planner puts it), moved by as
    little as it takes to read no raw voxel outside them. None when the level's grid has no such start."""
    low, high = -(-first // factor), (first + covered) // factor - size
    if low > high:
        return None
    centre = first + covered / 2 if centre is None else centre
    return min(max(start_index(centre, 1.0, factor, size, extent_raw), low), high)


def room_per_split(rule: PlanRule, record: str, volume: int, axes: str, shape: tuple[int, ...]) -> dict[str, int]:
    """How many whole footprints of the rule's crop each split holds in the volume: those of its range along the
    cut axis times those across the other axes; none when the volume holds no footprint."""
    extents = {axis: n for axis, n in zip(axes, shape) if axis != "c"}
    footprints = footprint(rule, axes)
    # the registry's volume id (record/<volume dir>), so both repos cut every volume alike
    axis, ranges = split_ranges(f"{record}/v{volume}.zarr", extents, footprints, rule.split)
    across = 1
    for other in extents:
        across *= extents[other] // footprints[other] if other != axis else 1
    return {split: (high - low) // footprints[axis] * across for split, (low, high) in ranges.items()}


def share_out(rule: PlanRule, record: str, rooms: list[dict[str, int]]) -> list[dict[str, int]]:
    """Per volume, how many of the record's `samples[split]` crops it gets: each crop picks a volume in proportion
    to the room it holds in the split (`rooms`, one entry per volume). The picks of a split come in order from
    one Random, so a larger count only adds to each volume's share."""
    shares: list[dict[str, int]] = [{} for _ in rooms]
    for split in sorted(rule.split["fractions"]):
        weights = [held.get(split, 0) for held in rooms]
        picked: Counter[int] = Counter()
        if any(weights):
            rng = random.Random(f"{rule.seed}:{record}:{split}")
            picked.update(rng.choices(range(len(rooms)), weights=weights, k=rule.samples.get(split, 0)))
        for index, share in enumerate(shares):
            share[split] = picked[index]
    return shares


# ponytail: a sparse volume costs thousands of draws, each a label read, and a volume with nothing passable costs
# this many per split before it stops; scan the label coarsely once and draw from where it is annotated.
GIVE_UP = 2000   # rejected draws in a row after which a split of a volume ends with what it has
UNIT_GIVE_UP = 8  # rejected draws in a row, per footprint a unit holds, after which the next unit is drawn from
BYTE_CAP = "byte_cap"   # a selection's `ended`: the job's byte cap ended the volume's draws


class DrawsEnded(Exception):
    """Raised by a `keep` to end a volume's draws with what they kept (`select_samples`): `why` is the word its
    selection then carries as `ended`, BYTE_CAP for the job's byte cap."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


def select_samples(rule: PlanRule, record: str, volume: int, axes: str, shape: tuple[int, ...],
                   voxel_size_nm: dict[str, float], counts: dict[str, int],
                   keep: Callable[[dict], str | None] | None = None,
                   fetch: Callable[[dict], None] | None = None) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """Sample descriptors per split, placed at random: the raw voxels the coarsest level covers lie inside the
    volume and, along the volume's cut axis (`split_ranges`), inside the split's range; along a scaled axis they
    start on a multiple of the coarsest factor. Each finer level is placed by `level_start`, so no level reads a
    voxel outside the coarsest one. Crops of a split may overlap, but a position drawn again is not listed twice,
    and one where a level has no start (`levels`) is not listed; a split whose range holds no footprint gets none.

    A crop that is one voxel along t or z names its frame or its plane there (`plane`: `{"t": 17, "z": 3}`) and
    has `starts` along the other axes. One with more names its `size` and has a start along that axis too. Along
    t a crop has a start, the same at every level, and no centre: `centre_nm` holds the axes of space.

    Without `keep` a split takes `counts[split]` draws, so a small volume gives fewer crops than draws. With
    `keep` (a sample descriptor → the name of the filter that rejects it, or None) it draws until `counts[split]`
    are kept or `GIVE_UP` draws in a row were rejected, a repeated position being one. `fetch` is given every
    sample that is kept, before it is listed. Either of them raising `DrawsEnded` ends the volume's draws, this
    split and the ones after it keeping what they have. Either way the draws come in order from one Random, so a
    larger count extends a smaller count's list.

    Of a raw the rule gathers the crops of a split lie on as few units as hold them: a read of such a raw costs
    the unit it lies in. A unit is one index along some axes: t and z, those the volume has, for a raw named by
    `rule.gather` (a plane), t for one named by `rule.gather_frames` (a frame). The starts along those axes come
    in one order per volume, shuffled by the seed, the record and the volume, and a split goes through those
    inside its range. Each gives as many crops as footprints fit side by side in it, placed at random along the
    other axes, or stops after `UNIT_GIVE_UP` rejected draws in a row per footprint; when all were gone through
    and crops are owed, they are gone through again. So the splits of a volume and a larger count draw from the
    same units, and a crop of several frames or planes lies on a run of them.

    Also the selection, per split: {"wanted", "staged", "draws", "rejected": {"repeat", "levels" or a filter's
    name: count}}, "units" (the units a gathered raw's crops start on) and "ended" (the `DrawsEnded`'s
    word) once the draws ended early."""
    space = [axis for axis in axes if axis != "c"]
    extents = {axis: shape[axes.index(axis)] for axis in space}
    sizes, footprints, scaled = crop_shape(rule, axes), footprint(rule, axes), scaled_axes(rule, axes)
    coarsest = max(rule.levels)
    cut, ranges = split_ranges(f"{record}/v{volume}.zarr", extents, footprints, rule.split)
    thin = [axis for axis in space if axis not in "yx" and sizes[axis] == 1]   # named by `plane`
    placed = [axis for axis in space if axis not in thin]                      # of `centre_nm` and `starts`
    deep = {axis: sizes[axis] for axis in placed if axis not in "yx"}
    centred = [axis for axis in placed if axis != "t"]                         # of `centre_nm`: the axes of space
    out: dict[str, list[dict]] = {}
    selection: dict[str, dict] = {}
    stopped: str | None = None
    # the axes a unit of a gathered raw is one index along: a plane's, a frame's, or none
    unit_axes = "tz" if volume in rule.gather else "t" if volume in rule.gather_frames else ""
    along = [axis for axis in space if axis in unit_axes]
    gathered = bool(along)
    order: list[tuple[int, ...]] = []
    if gathered and all(extents[axis] >= footprints[axis] for axis in along):
        order = list(itertools.product(*(range(0, extents[axis] - footprints[axis] + 1,
                                               coarsest if axis in scaled else 1) for axis in along)))
        random.Random(f"{rule.seed}:{record}:v{volume}:units").shuffle(order)
    for split, (low, high) in ranges.items():
        rng = random.Random(f"{rule.seed}:{record}:v{volume}:{split}")
        # per axis: the first start and how many there are, a step of the coarsest factor apart along a scaled axis
        steps = {axis: coarsest if axis in scaled else 1 for axis in space}
        bounds = {axis: (low, high) if axis == cut else (0, extents[axis]) for axis in space}
        choices = {axis: (bounds[axis][1] - footprints[axis] - bounds[axis][0]) // steps[axis] + 1 for axis in space}
        # a gathered raw: the units inside the split's range, and the footprints one holds side by side
        units = [unit for unit in order
                 if all(bounds[axis][0] <= start <= bounds[axis][1] - footprints[axis]
                        for axis, start in zip(along, unit))]
        wanted = counts.get(split, 0) if all(n > 0 for n in choices.values()) and (units or not gathered) else 0
        accepted: list[dict] = []
        drawn: set[tuple[int, ...]] = set()
        rejected: Counter[str] = Counter()
        draws = run = 0
        holds = 1
        for axis in space:
            if axis not in along:
                holds *= max((bounds[axis][1] - bounds[axis][0]) // footprints[axis], 1)
        unit, given, missed, used = 0, 0, 0, set()   # the unit drawn from, its crops and rejections in a row
        while stopped is None and len(accepted) < wanted and (draws < wanted if keep is None else run < GIVE_UP):
            draws += 1
            if gathered and (given >= holds or missed >= UNIT_GIVE_UP * holds):
                unit, given, missed = (unit + 1) % len(units), 0, 0
            first = {axis: units[unit][along.index(axis)] if axis in along
                     else bounds[axis][0] + rng.randrange(choices[axis]) * steps[axis] for axis in space}
            at = tuple(first[axis] for axis in space)
            reason = "repeat" if at in drawn else None
            drawn.add(at)
            if reason is None:
                starts = {str(factor): [level_start(first[axis], footprints[axis], factor, sizes[axis], extents[axis])
                                        if axis in scaled else first[axis] for axis in placed]
                          for factor in rule.levels}
                if any(start is None for level in starts.values() for start in level):
                    reason = "levels"
            if reason is None:
                sample = {"plane": {axis: first[axis] for axis in thin}, **({"size": deep} if deep else {}),
                          "centre_nm": [(first[axis] + footprints[axis] / 2) * voxel_size_nm[axis] for axis in centred],
                          "levels": list(rule.levels), "patch": rule.patch, "starts": starts}
                try:
                    reason = keep(sample) if keep else None
                    if reason is None and fetch is not None:
                        fetch(sample)
                except DrawsEnded as end:
                    stopped, draws = end.why, draws - 1   # a draw not finished: neither kept nor rejected
                    break
            if reason:
                rejected[reason] += 1
                run, missed = run + 1, missed + 1
                continue
            run, given, missed = 0, given + 1, 0
            used.add(tuple(first[axis] for axis in along))
            accepted.append(sample)
        out[split] = accepted
        selection[split] = {"wanted": wanted, "staged": len(accepted), "draws": draws, "rejected": dict(rejected),
                            **({"units": len(used)} if gathered else {}), **({"ended": stopped} if stopped else {})}
    return out, selection


@dataclass(frozen=True)
class LevelPlan:
    """One level's box (origin and extent in raw index space), its stored shape and, for each chunk a sample
    touches, the parts of it that samples cover (`covered`): one (first row, row after the last, first column,
    column after the last) per sample, on the level's grid. The parts of one sample over its chunks are its box,
    and a chunk holds the source in its parts and the fill value beside them. `shape` and the chunk tuples span
    the stored axes; `c` is 1 and 0 here, the writer expands it per channel."""
    factor: int
    origin: dict[str, int]
    extent: dict[str, int]
    shape: tuple[int, ...]
    covered: dict[tuple[int, ...], frozenset[tuple[int, int, int, int]]]

    @property
    def chunks(self) -> frozenset[tuple[int, ...]]:
        """The chunks the level's samples touch: the ones that are written."""
        return frozenset(self.covered)


@dataclass(frozen=True)
class StagePlan:
    """The per-level plans in the order of the rule's levels; `patch` is the chunk edge on y and x. `scaled` names
    the axes a level scales (`scaled_axes`): along z a level of a deep rule holds one plane per `factor` raw ones,
    a level of a plane rule every plane. Along t every level holds every frame of its box."""
    levels: tuple[LevelPlan, ...]
    patch: int
    scaled: str = "yx"


def stage_plan(samples: dict[str, list[dict]], axes: str, shape: tuple[int, ...], levels: tuple[int, ...],
               patch: int) -> StagePlan:
    """Per level, the smallest box holding every sample (whole level blocks, origin on a sample start) and the
    chunks, one plane of one frame of patch × patch each on a grid anchored at the box origin, that some sample
    touches, each with the parts of it that samples cover. A level's box holds the same frames at every level:
    its origin and extent are scaled by the factor along the axes a level scales, never along t."""
    drawn = [sample for split in samples.values() for sample in split]
    if not drawn:
        raise ValueError("no samples planned")
    deep = drawn[0].get("size", {})
    placed = [axis for axis in axes if axis in "yx" or axis in deep]      # the axes of a sample's `starts`
    scaled = "".join(axis for axis in placed if axis != "t")               # those a level scales
    sizes = {axis: patch if axis in "yx" else deep.get(axis, 1) for axis in axes if axis != "c"}
    out = []
    for factor in levels:
        steps = {axis: factor if axis in scaled else 1 for axis in sizes}
        # per sample and axis, its first index on the level's grid: a start, or its plane
        firsts = [{axis: sample["starts"][str(factor)][placed.index(axis)] if axis in placed else sample["plane"][axis]
                   for axis in sizes} for sample in drawn]
        origin: dict[str, int] = {}
        extent: dict[str, int] = {}
        for axis in sizes:
            origin[axis] = min(first[axis] for first in firsts) * steps[axis]
            extent[axis] = max(first[axis] + sizes[axis] for first in firsts) * steps[axis] - origin[axis]
            if origin[axis] + extent[axis] > shape[axes.index(axis)]:
                raise ValueError(f"level {factor} box ends past the raw {axis} extent {shape[axes.index(axis)]}")
        level_shape = {"c": 1} | {axis: extent[axis] // steps[axis] for axis in sizes}
        covered: dict[tuple[int, ...], set[tuple[int, int, int, int]]] = {}
        for first in firsts:
            touched: dict[str, range | list[int]] = {"c": [0]}
            offset = {axis: first[axis] - origin[axis] // steps[axis] for axis in sizes}
            for axis in sizes:
                edge = patch if axis in "yx" else 1
                touched[axis] = range(offset[axis] // edge, (offset[axis] + sizes[axis] - 1) // edge + 1)
            for chunk in itertools.product(*(touched[axis] for axis in axes)):
                at = dict(zip(axes, chunk))
                part = [bound for axis in "yx" for bound in (max(offset[axis], at[axis] * patch),
                                                             min(offset[axis] + patch, (at[axis] + 1) * patch))]
                covered.setdefault(chunk, set()).add((part[0], part[1], part[2], part[3]))
        out.append(LevelPlan(factor=factor, origin=origin, extent=extent,
                             shape=tuple(level_shape[axis] for axis in axes),
                             covered={chunk: frozenset(parts) for chunk, parts in covered.items()}))
    return StagePlan(levels=tuple(out), patch=patch, scaled=scaled)


def planned_bytes(plan: StagePlan, itemsize: int, channels: int) -> int:
    """Bytes of the source the planned chunks hold once written, uncompressed: per chunk the voxels its parts
    cover, times channels and the item size. Voxels two samples share count for each of them, never beyond the
    chunk; the fill value beside the parts is not counted."""
    whole = plan.patch * plan.patch
    voxels = sum(min(whole, sum((bottom - top) * (right - left) for top, bottom, left, right in parts))
                 for level in plan.levels for parts in level.covered.values())
    return voxels * channels * itemsize
