"""`harness stage`: a binding's arrays and a plan rule → one sparse OME-Zarr 0.6 image per raw volume, labels
alongside, provenance under `attributes.mia` and stage.json from the same model (staging spec §4.1, §5, §6)."""
from datetime import datetime, timezone
import itertools
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeVar

import numpy as np
import zarr

from .api import Array
from .binding import ArrayBinding, Binding, LabelBinding, binding_hash, load_binding
from .filters import ordered
from .io import IO, BudgetExceeded, HostNotAllowed, _split
from .boxes import write_crop_boxes
from .plan import (BYTE_CAP, DrawsEnded, LevelPlan, PlanInput, PlanRule, StagePlan, planned_bytes, room_per_split,
                   select_samples, share_out, stage_plan)
from .provenance import (VOXEL_AXIS, Artifact, Geometry, Plan, Provenance, SourceFile, Verification,
                         convention_attributes, stage_step,
                         VolumeSummary, VoxelAxis, merge_geometry, stage_json, summary)
from .pyramid import (Pyramid, PyramidInfo, _canonical, _read_yx, block_mean, chunk_blocks, down_planes,
                      open_pyramid, read_run, reads_whole_planes, stored_parts, stride, write_pyramid,
                      write_volume_groups)

from .run import open_arrays

# What identifies a staged volume in place of this code's commit: the worker reads the same file. Change it when
# `stage` would write other arrays, levels or layout for the same binding, plan and voxel size: every volume is
# then staged again. tests/test_stage_version.py fails when the output changes and this does not.
STAGE_VERSION = (Path(__file__).parent / "STAGE_VERSION").read_text().strip()

T = TypeVar("T")
GEOMETRY_SAMPLES = 8   # planned samples per volume re-read through the snippet, at every level
SAMPLE_CHUNKS = 8      # written level-0 chunks per channel whose covered parts feed the intensity sample
SAMPLE_KEEP = 4096     # values kept per channel (sorted) in stage.json's intensity_sample


@dataclass
class _Group:
    """One array of a volume to write: the raw or one label, its binding, stored axes, plan and name."""
    kind: Literal["raw", "label"]
    array: Array
    binding: ArrayBinding
    axes: str
    plan: StagePlan
    path: str                  # under v<i>.zarr: "raw" or "labels/<label_key>"
    name: str                  # "v<i>" or "v<i>/<label_key>", for error lines


@dataclass
class _Volume:
    """One raw volume planned for writing: its voxel size, samples and groups, raw first. `selection` is how the
    samples were found (`select_samples`), where that is worth telling (`_plan_volume`); a volume none of whose
    draws passed has no groups and is not written."""
    index: int
    voxel: dict[str, VoxelAxis]
    samples: dict[str, list[dict]]
    groups: list[_Group]
    selection: dict[str, dict] | None = None


def intensity_sample(p: Pyramid, level_plan: LevelPlan, patch: int, rng: np.random.Generator) -> list[list[float]]:
    """Per channel, up to SAMPLE_KEEP values from SAMPLE_CHUNKS random written level-0 chunks, sorted: what
    registration turns into normalisation bounds for `normalize.scope: volume|dataset` (buffers spec §3). Only
    the parts of a chunk that samples cover are read (`LevelPlan.covered`), so no fill value enters the sample,
    and only finite values are kept: JSON holds no NaN or infinity. `p` is an open Pyramid."""
    size = dict(zip(p.axes, p.levels[0].shape))
    chunks = sorted(level_plan.chunks)
    out = []
    for channel in range(size.get("c", 1)):
        values = []
        for k in rng.choice(len(chunks), min(SAMPLE_CHUNKS, len(chunks)), replace=False):
            at = dict(zip(p.axes, chunks[k]))
            plane = {axis: at[axis] for axis in "tz" if axis in at} | ({"c": channel} if "c" in at else {})
            for top, bottom, left, right in sorted(level_plan.covered[chunks[k]]):
                region = {"y": slice(top, bottom), "x": slice(left, right)} | plane
                values.append(np.asarray(p.read(0, region)).ravel())
        pooled = np.concatenate(values)
        pooled = pooled[np.isfinite(pooled)]
        if pooled.size > SAMPLE_KEEP:
            pooled = rng.choice(pooled, SAMPLE_KEEP, replace=False)
        out.append(np.sort(pooled).tolist())
    return out


def _voxel_size(array: Array, voxel: dict[str, VoxelAxis]) -> tuple[dict[str, VoxelAxis], list[str]]:
    """Per axis of space: what the file says (recorded as `source: file`), else the caller's value; and the axes
    that have neither, for the caller to refuse rather than guess. Time has no entry: along t a voxel is a frame."""
    found = {a: VoxelAxis(float(nm), "file") for a, nm in (array.voxel_size_nm or {}).items() if nm is not None}
    merged = {**voxel, **found}
    spatial = [a for a in _canonical(array.axes) if a not in "tc"]
    return {a: merged[a] for a in spatial if a in merged}, [a for a in spatial if a not in merged]


def _shape(array: Array) -> tuple[int, ...]:
    """The array's shape in stored (canonical) axis order."""
    size = dict(zip(array.axes, array.shape))
    return tuple(size[a] for a in _canonical(array.axes))


def _channels(array: Array) -> int:
    """The array's channel count (1 without a c axis)."""
    return dict(zip(array.axes, array.shape)).get("c", 1)


def _planes(array: Array, sample: dict, patch: int, last: dict, factor: int = 1, ramp: bool = False):
    """The raw pixels of `array` under the sample's box at level `factor`, one (C, rows, cols) block per raw plane
    the box covers, in order, a frame at a time: its full-resolution box at 1, its whole footprint at the coarsest.
    A plane crop has one plane a frame, and of an array read by whole planes (`reads_whole_planes`) keeps the last
    plane read in `last` (per array and channel), for the next draw on it. A deep crop is read as boxes of planes
    (`read_run`), each when its first plane is wanted, and with `ramp` as boxes that start one plane deep: a test
    that is satisfied early reads little past the plane that settles it. A crop's frames are the same at every
    level."""
    deep = sample.get("size") or {}
    starts = dict(zip([a for a in "tzyx" if a in "yx" or a in deep], sample["starts"][str(factor)]))
    rows = slice(starts["y"] * factor, (starts["y"] + patch) * factor)
    cols = slice(starts["x"] * factor, (starts["x"] + patch) * factor)
    channels = [{"c": channel} if "c" in array.axes else {} for channel in range(_channels(array))]
    if "t" in deep:
        frames = [{"t": frame} for frame in range(starts["t"], starts["t"] + deep["t"])]
    else:
        frames = [{"t": sample["plane"]["t"]}] if "t" in sample["plane"] else [{}]
    for frame in frames:
        if "z" in deep:
            along = range(starts["z"] * factor, (starts["z"] + deep["z"]) * factor)
            for blocks in zip(*(read_run(array, frame | channel, along, rows, cols, ramp=ramp)
                                for channel in channels)):
                yield np.stack(blocks)
            continue
        plane = frame | ({"z": sample["plane"]["z"]} if "z" in sample["plane"] else {})
        blocks = []
        for number, channel in enumerate(channels):
            outer = plane | channel
            if not reads_whole_planes(array):
                blocks.append(_read_yx(array, outer, rows, cols))
                continue
            kept = (id(array), number)
            if last.get(kept, (None,))[0] != outer:
                last[kept] = (outer, _read_yx(array, outer, slice(None), slice(None)))
            blocks.append(last[kept][1][rows, cols])
        yield np.stack(blocks)


def _box(array: Array, sample: dict, patch: int, last: dict) -> np.ndarray:
    """The sample's full-resolution box of `array`: (C, P, P) for a plane crop of one frame, (C, N, P, P) for a
    crop with a size, N its planes over all its frames."""
    planes = list(_planes(array, sample, patch, last))
    return np.stack(planes, axis=1) if sample.get("size") else planes[0]


class _Footprint:
    """The labels over a sample's whole footprint, a plane at a time across every label paired with its raw: what a
    label filter is given. Each pass reads afresh, and reads no box past the one where the filter stops looking."""

    def __init__(self, labels: list[Array], sample: dict, patch: int, last: dict, coarsest: int):
        self.read = lambda: (plane for label in labels
                             for plane in _planes(label, sample, patch, last, coarsest, ramp=True))

    def __iter__(self):
        return self.read()


def keeper(rule: PlanRule, raw: Array, labels: list[Array]) -> Callable[[dict], str | None] | None:
    """`select_samples`' `keep` for a raw and the labels paired with it: the name of the first of the rule's filters
    the sample fails, or None. A raw filter is given the sample's full-resolution box, a label filter the labels
    over its whole footprint (the coarsest level's box on every axis), a plane at a time: annotation anywhere in
    the crop is annotation. A filter's box is read when its turn comes, labels before the raw (`filters.FILTERS`),
    so a sample a label filter rejects costs no raw read. None for a rule without filters."""
    tests = ordered(rule.filters)
    if not tests:
        return None
    last: dict = {}
    coarsest = max(rule.levels)

    def keep(sample: dict) -> str | None:
        boxes: dict = {}
        for name, test, reads, parameters in tests:
            if reads not in boxes:
                boxes[reads] = (_box(raw, sample, rule.patch, last) if reads == "raw"
                                else _Footprint(labels, sample, rule.patch, last, coarsest))
            if not test(boxes[reads], **parameters):
                return name
        return None

    return keep


def _planned(array: Array, samples: dict[str, list[dict]], rule: PlanRule) -> tuple[str, StagePlan, int]:
    """An array's canonical axes, the plan of `samples` on it and the bytes of the source that plan's chunks hold
    once written (`planned_bytes`)."""
    axes = _canonical(array.axes)
    plan = stage_plan(samples, axes, _shape(array), rule.levels, rule.patch)
    return axes, plan, planned_bytes(plan, np.dtype(array.dtype).itemsize, _channels(array))


def _raw_planes(plan: StagePlan, axes: str, level: int, chunk: tuple[int, ...],
                kind: str) -> frozenset[tuple[int | None, int | None]]:
    """The raw (frame, z plane) pairs a chunk of `level` is made from (`stored_parts`), None for an axis the array
    lacks: what `chunk_blocks` takes as `only`."""
    origin, at = plan.levels[level].origin, dict(zip(axes, chunk))
    frame = origin["t"] + at["t"] if "t" in at else None
    if "z" not in at:
        return frozenset([(frame, None)])
    thick = plan.levels[level].factor if "z" in plan.scaled else 1
    return frozenset((frame, origin["z"] + at["z"] * thick + part) for part in stored_parts(thick, kind))


def _ahead(arrays: list[Array], rule: PlanRule) -> Callable[[dict], None]:
    """`select_samples`' `fetch`: ahead of the write, the reads writing the kept samples makes, so the job's byte
    cap is met at the draw, where ending costs nothing written, and the samples kept are fetched whole. Of an
    array read by region a kept sample's reads are its own box at every level (`stage_plan` over it alone),
    whatever was kept before it: `write_pyramid` asks for the same voxels part by part, so it fetches nothing
    more. An array read by whole planes is read as the write reads it: for each raw plane the sample touches, the
    box that spans every part the samples kept so far cover of it (`chunk_blocks`), so the last read of a plane
    is the write's.
    ponytail: for an array read by whole planes the plan is recomputed over every kept sample per kept sample, n²
    in the crops of a volume."""
    kept: list[dict] = []

    def fetch(sample: dict) -> None:
        kept.append(sample)
        for n, array in enumerate(arrays):
            kind = "raw" if n == 0 else "label"
            axes, plan, _ = _planned(array, {"": [sample]}, rule)
            touched = None
            if reads_whole_planes(array):
                touched = frozenset().union(*(_raw_planes(plan, axes, i, chunk, kind)
                                              for i, level in enumerate(plan.levels) for chunk in level.chunks))
                plan = _planned(array, {"": kept}, rule)[1]
            for _ in chunk_blocks(array, plan, axes, _channels(array), kind, touched):
                pass

    return fetch


def _ends_at_cap(read: Callable[[dict], T]) -> Callable[[dict], T]:
    """`read` (a `keep` or a `fetch`), a read of its that the job's byte cap refuses ending the volume's draws
    (`DrawsEnded`) instead of the stage: the crops kept before it are in the job's blocks and are written."""

    def guarded(sample: dict) -> T:
        try:
            return read(sample)
        except BudgetExceeded as refused:
            raise DrawsEnded(BYTE_CAP) from refused

    return guarded


def _within(fetch: Callable[[dict], None], arrays: list[Array], rule: PlanRule, used: int, cap: int,
            volume: int) -> Callable[[dict], None]:
    """`fetch`, after a count of the crops kept so far: BudgetExceeded once they, planned on `arrays` (a raw and its
    labels), hold more than `cap` bytes with the `used` ones of the volumes before. A plan's chunks are counted
    again as it grows, so a record over the cap stops there, before the crop's footprint is read, and not at its
    last draw."""
    kept: list[dict] = []

    def fetch_within(sample: dict) -> None:
        kept.append(sample)
        # ponytail: counted when the crops kept have doubled, so a stop can come at twice the crops it needed
        if len(kept) & (len(kept) - 1) == 0:
            needed = used + sum(_planned(array, {"": kept}, rule)[2] for array in arrays)
            if needed > cap:
                raise BudgetExceeded(f"plan exceeds stage cap: {needed} > {cap} bytes after {len(kept)} "
                                     f"crop{'s' if len(kept) > 1 else ''} of v{volume}")
        fetch(sample)

    return fetch_within


def _plan_volume(i: int, raw: Array, binding: Binding, labels: list[Array], rule_input: PlanInput,
                 voxel: dict[str, VoxelAxis], errors: list[str], counts: dict[str, int], used: int = 0,
                 cap: int | None = None) -> _Volume | None:
    """Raw `i`'s samples (`counts` per split, its share of the record's) and its groups' plans, or None after an
    error line. Under filters each draw's boxes are read and tested (`keeper`); what writing a kept draw reads is
    read from every array (`_ahead`), so a volume whose draws the job's byte cap ends keeps what it had and its
    selection says `ended`. The selection is kept where the rule has filters, where a split kept fewer crops than
    it owed and where the raw's crops were gathered. A raw none of whose draws was kept comes back without groups,
    and with `cap` (the stage
    cap, `used` bytes of it planned by the volumes before) the draws end with BudgetExceeded once what they kept is
    over it (`_within`)."""
    rule = rule_input.rule
    vox, missing = _voxel_size(raw, voxel)
    if missing:
        errors.append(f"raw {i}: voxel size unknown for axes {missing}")
        return None
    mine = [(lb, arr) for lb, arr in zip(binding.labels, labels) if lb.pairs_with == i]
    spatial = {a: n for a, n in zip(_canonical(raw.axes), _shape(raw)) if a != "c"}
    for lb, arr in mine:   # a label may lack the raw's c axis; every spatial extent must match
        if {a: n for a, n in zip(_canonical(arr.axes), _shape(arr)) if a != "c"} != spatial:
            errors.append(f"raw {i}: label {lb.label_key} shape {list(_shape(arr))} differs from raw "
                          f"{list(_shape(raw))}")
            return None
    axes = _canonical(raw.axes)
    arrays = [raw] + [arr for _, arr in mine]
    keep = keeper(rule, raw, arrays[1:])
    fetch = _ends_at_cap(_ahead(arrays, rule))
    if cap is not None:
        fetch = _within(fetch, arrays, rule, used, cap, i)
    samples, selection = select_samples(rule, binding.record, i, axes, _shape(raw), {a: v.nm for a, v in vox.items()},
                                        counts, _ends_at_cap(keep) if keep else None, fetch)
    told = any(counts["staged"] < counts["wanted"] or "units" in counts for counts in selection.values())
    if not rule.filters and not _ended(selection) and not told:
        selection = None
    if not any(samples.values()):
        return _Volume(i, vox, samples, [], selection)

    def group(kind: Literal["raw", "label"], array: Array, b: ArrayBinding, path: str, name: str) -> _Group:
        axes, plan, _ = _planned(array, samples, rule)   # same boxes for every group; a label's chunks lack c
        return _Group(kind, array, b, axes, plan, path, name)

    groups = [group("raw", raw, binding.raw[i], "raw", f"v{i}")]
    groups += [group("label", arr, lb, f"labels/{lb.label_key}", f"v{i}/{lb.label_key}") for lb, arr in mine]
    unrecorded = [f"raw {i}" + (f": label {g.binding.label_key}" if isinstance(g.binding, LabelBinding) else "")
                  for g in groups if not g.binding.urls]
    if unrecorded:   # derived_from is the only record of which bytes were staged; it may not be empty
        errors.extend(f"{where}: no source URLs to record" for where in unrecorded)
        return None
    return _Volume(i, vox, samples, groups, selection)


def geometry_check(group: _Group, p: Pyramid, samples: dict[str, list[dict]], patch: int,
                   errors: list[str]) -> dict:
    """The first GEOMETRY_SAMPLES planned samples (train, val, test), every level, every frame and every plane of
    each, read through the reader against a fresh snippet read of their raw_index_box (a frame at a time, a deep
    one as boxes of planes, `read_run`), block-meaned or strided afresh (staging spec §6)."""
    down = block_mean if group.kind == "raw" else stride
    drawn = [s for split in ("train", "val", "test") for s in samples.get(split, [])][:GEOMETRY_SAMPLES]
    channels = _channels(group.array)
    mismatches = []
    for k, sample in enumerate(drawn):
        for level, info in enumerate(p.levels):
            region = p.locate(level, sample)
            box = p.raw_index_box(level, region)
            deep = isinstance(region.get("z"), slice)
            thick = p.step(level, "z") if deep else 1   # raw planes per staged plane
            depth = (region["z"].stop - region["z"].start) if deep else 1
            frames = range(*box["t"]) if "t" in box else [None]
            staged = np.asarray(p.read(level, region)).reshape(len(frames), channels, depth, patch, patch)

            def fresh_planes(frame: int | None, channel: int) -> list[np.ndarray]:
                """The sample's staged planes of one frame and channel, from the raw planes they cover: the mean
                of `thick` raw planes, or of a label the middle one."""
                outer = ({"t": frame} if frame is not None else {}) | ({"c": channel} if "c" in group.axes else {})
                rows, cols = slice(*box["y"]), slice(*box["x"])
                if "z" not in box:
                    return [down(_read_yx(group.array, outer, rows, cols), info.factor)]
                first, stop = box["z"][0], box["z"][0] + depth * thick
                if thick == 1 or group.kind == "label":
                    along = range(first + (thick - 1) // 2, stop, thick)
                    return [down(plane, info.factor) for plane in read_run(group.array, outer, along, rows, cols)]
                planes = read_run(group.array, outer, range(first, stop), rows, cols)
                return [down_planes(list(itertools.islice(planes, thick)), info.factor, "raw") for _ in range(depth)]

            fresh = np.stack([np.stack([np.stack(fresh_planes(frame, c)) for c in range(channels)])
                              for frame in frames]).astype(staged.dtype, copy=False)
            if not np.array_equal(staged, fresh, equal_nan=True):   # a NaN pixel staged as NaN is the same pixel
                ours, theirs = staged.astype(np.float64), fresh.astype(np.float64)
                diff = float(np.where(np.isnan(ours) & np.isnan(theirs), 0, np.abs(ours - theirs)).max())
                mismatches.append({"sample": k, "level": level, "max_abs_diff": diff})
                errors.append(f"{group.name} {info.path}: sample {k} differs from a fresh source read "
                              f"(max abs diff {diff})")
    return {"samples": len(drawn), "levels": len(p.levels), "mismatches": mismatches}


def _derived_from(b: ArrayBinding, access: str, snippets_commit: str, io: IO) -> list[SourceFile]:
    """One entry per URL of the binding: its validators (and files.json's sha256 when it has one), the snippet."""
    out = []
    for url in b.urls:
        file_url, member = _split(url)
        manifest = io.cache.manifest_get(file_url) or {}
        validators = {**io.validators.get(file_url, {}),
                      **({"sha256": manifest["sha256"]} if "sha256" in manifest else {})}
        out.append(SourceFile(url=file_url, member=member, validators=validators,
                              snippet={"name": b.snippet, "commit": snippets_commit}, access=access))
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_volume(volume: _Volume, out: Path, binding: Binding, artifact: Artifact, rule_input: PlanInput, io: IO,
                  rng: np.random.Generator, errors: list[str], started: str) -> tuple[VolumeSummary, list[dict]]:
    """Write every group of the volume, check its geometry, then set its `mia` and its `provenance:` staging step
    once; then the volume root, whose step lists every group's inputs."""
    rule = rule_input.rule
    vdir = out / f"v{volume.index}.zarr"
    nm = {a: v.nm for a, v in volume.voxel.items()}
    plan = Plan(samples=volume.samples)
    # the staging step's parameters: what the command received
    parameters = {"binding": binding.model_dump(mode="json"), "plan": rule.document(),
                  "voxel_size": {a: VOXEL_AXIS.dump_python(v, mode="json") for a, v in volume.voxel.items()}}
    provenances, sources, checks, infos, sample = [], [], [], [], []
    for group in volume.groups:
        label = group.binding if isinstance(group.binding, LabelBinding) else None
        names = {"label_key": label.label_key, "segmentation_type": label.segmentation_type} if label else {}
        # what the writer (name, colors) and the reader (sparse, raw extent) need until `mia` is set
        provisional = {"kind": group.kind, **names, "plan": plan.model_dump(mode="json"),
                       "geometry": {"axes": group.axes, "raw_shape": list(_shape(group.array))}}
        info = write_pyramid(group.array, vdir / group.path, plan=group.plan, voxel_size_nm=nm, kind=group.kind,
                             coordinate_system=f"{binding.record}.v{volume.index}", mia=provisional,
                             downsampling_metadata={"method": "mean" if group.kind == "raw" else "nearest",
                                                    "factors": list(rule.levels), "module": "mia_harness.pyramid",
                                                    "commit": artifact.harness_commit, "edge": "clip",
                                                    "nearest_offset": "(L-1)//2"})
        infos.append(info)
        p = open_pyramid(vdir / group.path)
        geometry = geometry_check(group, p, volume.samples, rule.patch, errors)
        checks.append({**geometry, "mismatches": [{"group": group.name, **m} for m in geometry["mismatches"]]})
        if group.kind == "raw":
            sample = intensity_sample(p, group.plan.levels[0], rule.patch, rng)
        group_sources = _derived_from(group.binding, group.array.access, binding.snippets_commit, io)
        provenance = Provenance(
            segmentation_type=label.segmentation_type if label else None,
            geometry=Geometry(raw_shape=list(info.shape), source_axes=group.array.axes, axes=info.axes), plan=plan,
            statistics={"intensity_sample": sample} if group.kind == "raw" else None, checks={"geometry": geometry})
        step = stage_step(artifact, group_sources, parameters, started=started, ended=_now())
        attrs = zarr.open_group(vdir / group.path, mode="r+").attrs
        attrs.put({**attrs.asdict(), "mia": provenance.model_dump(mode="json"), **convention_attributes([step])})
        provenances.append(provenance)
        sources += group_sources
    labels = {g.binding.label_key: g.path for g in volume.groups if isinstance(g.binding, LabelBinding)}
    crops = f"v{volume.index}-crops"   # the planned crops as boxes a viewer draws over the volume
    write_crop_boxes(out / crops, volume.samples, nm)
    mia_root = summary(provenances) | {"crops": {"path": f"../{crops}", "format": "neuroglancer_annotations_v1"}}
    write_volume_groups(vdir, list(labels), mia_root,
                        convention_attributes([stage_step(artifact, sources, parameters, started=started, ended=_now())]))
    raw_info, raw_plan = infos[0], volume.groups[0].plan
    levels = [{"factor": li.factor, "path": li.path, "shape": list(li.shape), "scale_nm": li.scale_nm,
               "translation_nm": li.translation_nm, "origin": dict(lp.origin), "extent": dict(lp.extent)}
              for li, lp in zip(raw_info.levels, raw_plan.levels)]
    return VolumeSummary(path=vdir.name, axes=raw_info.axes, shape=list(raw_info.shape), dtype=raw_info.dtype,
                         voxel_size_nm=nm, levels=levels, labels=labels, intensity_sample=sample,
                         samples=volume.samples, selection=volume.selection,
                         access=volume.groups[0].array.access), checks


def _ended(selection: dict[str, dict] | None) -> bool:
    """Whether a volume's draws ended early (its selection says `ended`)."""
    return any(counts.get("ended") for counts in (selection or {}).values())


def _nothing_passed(rule: PlanRule, unstaged: list[dict]) -> str:
    """The error of a record none of whose draws was kept: the rule's filters, and per volume and split the draws
    taken and what rejected them."""
    searched = [f"{entry['volume'].removesuffix('.zarr')} {split}: {counts['draws']} draws, rejected "
                + ", ".join(f"{reason} {count}" for reason, count in counts["rejected"].items())
                for entry in unstaged for split, counts in entry["selection"].items() if counts["wanted"]]
    filters = f"passed the filters ({', '.join(entry['name'] for entry in rule.filters)})" if rule.filters else "was kept"
    return f"no crop {filters}: " + "; ".join(searched)


def stage(binding_path: Path, snapshot: Path, record_path: Path, io: IO, *, plan: PlanInput,
          voxel: dict[str, VoxelAxis], out: Path, seed: int = 0, stage_bytes: int | None = None) -> dict:
    """Open the arrays, share the record's crops among its raws, plan each raw that drew one and refuse a plan over
    `stage_bytes` before any voxel is written (as soon as the crops kept are over it); then write v<i>.zarr per
    planned raw with its labels and v<i>-crops, its crop boxes for a viewer, check the geometry, write provenance
    and stage.json. Nothing is fetched ahead of its draw: what writing a kept draw reads is read from every array
    then, so each read goes where its reader sends it, `io.open` by range into the job's blocks, `io.fetch` whole
    into the dataset cache, both within the job's byte cap, and the draws end at the cap with the crops kept
    (`selection.ended`); with no hosts every read is a cache hit, or the error names the file."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if stage_bytes is None:
        stage_bytes = int(os.environ.get("MIA_HARNESS_STAGE_BYTES", io.byte_cap))
    errors: list[str] = []
    unstaged: list[dict] = []    # the raws none of whose draws passed the rule's filters, with their selection
    volumes: list[VolumeSummary] = []
    checks: list[dict] = []
    artifact = None
    blocked: dict = {}
    rng = np.random.default_rng(seed)
    started = _now()
    try:
        binding = load_binding(binding_path)
        artifact = Artifact(id=plan.artifact_id, levels_key=plan.levels_key, binding_hash=binding_hash(binding_path),
                            plan_digest=plan.rule.digest(),
                            harness_commit=plan.harness_commit or os.environ.get("MIA_HARNESS_COMMIT", ""),
                            env_digest=plan.env_digest, snippets_commit=binding.snippets_commit,
                            record=binding.record, record_commit=binding.record_commit)
        raws, labels = open_arrays(binding, Path(snapshot), io)
        # the record's crops shared among its raws by the room each holds; a raw that drew none is not staged
        shares = share_out(plan.rule, binding.record,
                           [room_per_split(plan.rule, binding.record, i, _canonical(raw.axes), _shape(raw))
                            for i, raw in enumerate(raws)])
        drew: list[_Volume] = []
        budget = 0
        for i, raw in enumerate(raws):
            if any(shares[i].values()) and (v := _plan_volume(i, raw, binding, labels, plan, voxel, errors, shares[i],
                                                              budget, stage_bytes)) is not None:
                drew.append(v)
                budget += sum(planned_bytes(g.plan, np.dtype(g.array.dtype).itemsize, _channels(g.array))
                              for g in v.groups)
        planned = [v for v in drew if v.groups]
        # with its planes, those of every frame: registration shares the record's weight by planes, the unwritten
        # volumes' included
        unstaged = [{"volume": f"v{v.index}.zarr", "selection": v.selection,
                     "planes": extents.get("t", 1) * extents.get("z", 1)}
                    for v in drew if not v.groups
                    for extents in [dict(zip(_canonical(raws[v.index].axes), _shape(raws[v.index])))]]
        if not planned and not errors:
            if any(_ended(v.selection) for v in drew):
                errors.append(f"the job's byte cap ended the draws before a crop was kept ({io.bytes_fetched} of "
                              f"{io.byte_cap} bytes fetched)")
            else:
                errors.append(_nothing_passed(plan.rule, unstaged) if unstaged else "no samples planned")
        if budget > stage_bytes:
            errors.insert(0, f"plan exceeds stage cap: {budget} > {stage_bytes} bytes")
        else:
            for volume in planned:
                summary_, volume_checks = _write_volume(volume, out, binding, artifact, plan, io, rng, errors, started)
                volumes.append(summary_)
                checks += volume_checks
    except HostNotAllowed as e:
        errors.append(str(e))
        blocked = {"host_not_allowed": {"host": e.host, "chain": e.chain}}
    except BudgetExceeded as e:
        errors.append(str(e))
    except Exception as e:      # snippet code can raise anything; the report says what
        errors.append(f"{type(e).__name__}: {e}")
    report = stage_json(not errors, errors, artifact, volumes, io.bytes_fetched, {},
                        verification=Verification(checks={"geometry": merge_geometry(checks)})) | blocked
    if unstaged:
        report["unstaged"] = unstaged
    (out / "stage.json").write_text(json.dumps(report, separators=(",", ":")) + "\n")
    return report
