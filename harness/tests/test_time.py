"""A time series read as one array with a t axis: crops of one frame from any frame and crops of several frames,
staged, checked, read back and tensorized; where the crops of a series fall; the crop job's pictures."""
import dataclasses
import json
import struct
from pathlib import Path

import numpy as np
import pytest
import yaml
import zarr
from rangeserver import server  # noqa: F401  (fixture)
from test_deep import TENSORIZERS, mean_3d
from test_smoke import SNAP
from test_stage import SPLIT, VOXEL, io, plan_input, served  # noqa: F401  (io: fixture)

from mia_harness.api import AXES, check_array
from mia_harness.boxes import write_crop_boxes
from mia_harness.check import check_stage
from mia_harness.plan import PlanRule, select_samples, split_ranges, stage_plan
from mia_harness.pyramid import open_pyramid
from mia_harness.run import crop, smoke
from mia_harness.shard import shard_file, shard_shape
from mia_harness.stage import keeper, stage
from mia_harness.tensor_api import check_sample
from mia_harness.tensorize import read_stack, tensorize
from mia_harness.verify import verify

SERIES = (12, 8, 96, 96)                 # t, z, y, x: twelve frames of a volume one footprint deep
DEPTH, PATCH, LEVELS = 4, 16, (1, 2)     # a footprint of 8 × 32 × 32 voxels of one frame
COUNTS = {"train": 6, "val": 2, "test": 2}
NM = {"z": 300.0, "y": 8.0, "x": 8.0}


def rule(size, levels=LEVELS, counts=COUNTS, patch=PATCH, **more) -> PlanRule:
    return PlanRule(seed=0, patch=patch, levels=tuple(levels), samples=counts, split=SPLIT, channel_recipe=None,
                    size=size, **more)


def series_plan(size, **more):
    plan = plan_input(LEVELS, PATCH, COUNTS)
    return dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size=size, **more))


def write_series(directory: Path, shape=SERIES, axes="tzyx", labels: np.ndarray | None = None, **params):
    """A binding and a record over one .npy series (random values, so every frame differs) and its label."""
    rng = np.random.default_rng(0)

    def entry(name: str, values: np.ndarray) -> dict:
        np.save(directory / f"{name}.npy", values)
        return {"snippet": "npy-local", "urls": [], "params": {"path": str(directory / f"{name}.npy"), "axes": axes,
                                                               **params}}

    raw = rng.integers(0, 60000, shape, dtype=np.uint16)
    ids = rng.integers(0, 5, shape, dtype=np.uint16) if labels is None else labels
    binding = directory / "binding.yaml"
    binding.write_text(yaml.safe_dump({
        "record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40, "raw": [entry("raw", raw)],
        "labels": [{**entry("label", ids), "pairs_with": 0, "label_key": "gt", "segmentation_type": "instance"}],
        "reasons": []}))
    record = directory / "record.yaml"
    record.write_text(yaml.safe_dump({"license": {"spdx": "CC-BY-4.0"}, "technical": {"arrays": [
        {"role": "raw", "dtype": "uint16"}, {"role": "label", "dtype": "uint16"}]}}))
    return binding, record, {"raw": raw, "label": ids}


def staged_series(tmp_path, io, server, size, **more):  # noqa: F811
    binding, record, source = write_series(tmp_path)
    served(server, binding)
    report = stage(binding, SNAP, record, io, plan=series_plan(size, **more), voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    return tmp_path / "out", report, source


def drawn(report: dict) -> list[dict]:
    return [sample for split in report["volumes"][0]["samples"].values() for sample in split]


def test_the_harness_names_the_axes_its_readers_may_present():
    assert AXES == "tczyx"

    class Series:
        axes, shape, dtype, voxel_size_nm, access = "tzyx", SERIES, np.dtype("uint16"), None, "frame"

    check_array(Series())
    Series.axes = "tzy"   # no x
    with pytest.raises(ValueError, match="bad axes"):
        check_array(Series())


def test_crops_of_one_frame_come_from_any_frame_and_read_back_as_their_frame(tmp_path, io, server):  # noqa: F811
    out, report, source = staged_series(tmp_path, io, server, {"z": DEPTH})
    volume = report["volumes"][0]
    assert volume["axes"] == "tzyx" and check_stage(out)["ok"]
    samples = drawn(report)
    assert len(samples) == 10 and all(sample["size"] == {"z": DEPTH} for sample in samples)
    assert len({sample["plane"]["t"] for sample in samples}) > 3   # not the one time point of a binding of today
    for sample in samples:
        stack, frame = read_stack(out / "v0.zarr", sample), sample["plane"]["t"]
        assert stack.axes == "zyx" and len(sample["centre_nm"]) == 3
        for level in stack.levels:
            factor = level.factor
            z, y, x = (start * factor for start in sample["starts"][str(factor)])
            block = np.s_[z:z + DEPTH * factor, y:y + PATCH * factor, x:x + PATCH * factor]
            assert np.array_equal(level.img[0], mean_3d(source["raw"][frame][block], factor))
            nearest = (factor - 1) // 2
            assert np.array_equal(level.labels["gt"],
                                  source["label"][frame][block][nearest::factor, nearest::factor, nearest::factor])


def test_a_series_is_cut_along_t_and_no_split_shares_a_frame_with_another(tmp_path, io, server):  # noqa: F811
    _, report, _ = staged_series(tmp_path, io, server, {"z": DEPTH})
    extents = dict(zip("tzyx", SERIES))
    axis, ranges = split_ranges("r/v0.zarr", extents, {"t": 1, "z": 8, "y": 32, "x": 32}, SPLIT)
    assert axis == "t" and sorted(high - low for low, high in ranges.values()) == [2, 3, 7]
    frames = {split: {sample["plane"]["t"] for sample in samples}
              for split, samples in report["volumes"][0]["samples"].items()}
    for split, (low, high) in ranges.items():
        assert frames[split] and all(low <= frame < high for frame in frames[split])


def test_plan_digest_with_frames_golden():   # mia-workflows pins the same hex from its own plan_digest(rule_dict)
    split = {"policy": "fractions", "fractions": {"train": 0.8, "val": 0.1, "test": 0.1}, "seed": 0}
    frames = PlanRule(seed=0, patch=256, levels=(1, 2, 4), samples={"train": 1000, "val": 20, "test": 20},
                      split=split, channel_recipe=None, size={"t": 8, "z": 32}, gather_frames=(0,))
    assert frames.digest() == "c8220f5e1ee89757997d9192c1c61e1deab19c33b57c524e199ac2d564994401"
    assert "gather_frames" not in dataclasses.replace(frames, gather_frames=()).document()


def test_the_cut_of_a_series_golden():   # tests/test_buffers_register.py of mia-workflows asserts the same numbers
    """A series of 450 volumes under a crop of one frame is cut into runs of 360, 45 and 45 frames, and every
    split draws from the whole depth; under a crop of eight frames the tail joins the last range."""
    eighty = {"policy": "fractions", "fractions": {"train": 0.8, "val": 0.1, "test": 0.1}, "seed": 0}
    volumes = split_ranges("r/v0.zarr", {"t": 450, "z": 100, "y": 2048, "x": 2048},
                           {"t": 1, "z": 64, "y": 512, "x": 512}, eighty)
    assert volumes == ("t", {"test": (360, 405), "train": (0, 360), "val": (405, 450)})
    movie = split_ranges("r/v0.zarr", {"t": 450, "y": 2048, "x": 2048}, {"t": 8, "y": 512, "x": 512}, eighty)
    assert movie == ("t", {"test": (360, 408), "train": (0, 360), "val": (408, 450)})   # 56 footprints: 45, 6, 5
    short = split_ranges("r/v0.zarr", {"t": 4, "z": 100, "y": 2048, "x": 2048},
                         {"t": 1, "z": 64, "y": 512, "x": 512}, eighty)
    assert short == ("t", {"test": (2, 3), "train": (0, 2), "val": (3, 4)})   # of equal axes the first: t before y


def test_a_crop_of_several_frames_holds_the_same_frames_at_every_level(tmp_path, io, server):  # noqa: F811
    out, report, source = staged_series(tmp_path, io, server, {"t": 3, "z": DEPTH})
    assert check_stage(out)["ok"]
    volume = report["volumes"][0]
    assert [level["scale_nm"]["t"] for level in volume["levels"]] == [1.0, 1.0]      # no level scales time
    assert [level["scale_nm"]["z"] for level in volume["levels"]] == [300.0, 600.0]
    for sample in drawn(report):
        assert sample["plane"] == {} and sample["size"] == {"t": 3, "z": DEPTH}
        first = {level: starts[0] for level, starts in sample["starts"].items()}
        assert len(set(first.values())) == 1 and len(sample["centre_nm"]) == 3   # a start along t, a centre of space
        stack = read_stack(out / "v0.zarr", sample)
        assert stack.axes == "tzyx"
        for level in stack.levels:
            factor = level.factor
            t, *space = sample["starts"][str(factor)]
            z, y, x = (start * factor for start in space)
            block = np.s_[z:z + DEPTH * factor, y:y + PATCH * factor, x:x + PATCH * factor]
            assert level.img.shape == (1, 3, DEPTH, PATCH, PATCH) and level.labels["gt"].shape == (3, DEPTH, PATCH, PATCH)
            nearest = (factor - 1) // 2
            for k in range(3):
                assert np.array_equal(level.img[0, k], mean_3d(source["raw"][t + k][block], factor))
                assert np.array_equal(level.labels["gt"][k],
                                      source["label"][t + k][block][nearest::factor, nearest::factor, nearest::factor])


def test_a_missing_chunk_of_a_middle_frame_fails_check_stage(tmp_path, io, server):  # noqa: F811
    out, report, _ = staged_series(tmp_path, io, server, {"t": 3, "z": DEPTH})
    raw = open_pyramid(out / "v0.zarr" / "raw")
    sample = drawn(report)[0]
    middle = sample["starts"]["1"][0] + 1 - raw.levels[0].origin["t"]   # the sample's second frame, in the array
    array = raw._arrays[0]
    assert array.chunks == (1, 1, PATCH, PATCH) and array.shards[0] == 1 and array.shape[0] > 1   # one frame a shard
    shard_file(out / "v0.zarr" / "raw" / "s0", (middle, 0, 0, 0)).unlink()
    found = check_stage(out)
    assert not found["ok"] and any("not staged" in error for error in found["errors"])


def test_a_shard_holds_one_frame_of_a_series_with_z_and_64_frames_of_one_without(tmp_path, io, server):  # noqa: F811
    assert shard_shape("tzyx", (200, 100, 2048, 2048), (1, 1, 256, 256)) == (1, 64, 1024, 1024)
    assert shard_shape("tcyx", (200, 3, 2048, 2048), (1, 1, 256, 256)) == (64, 1, 1024, 1024)
    assert shard_shape("zyx", (100, 2048, 2048), (1, 256, 256)) == (64, 1024, 1024)
    # a movie: frames of one plane. zarr reads what the appending writer wrote, value for value
    binding, record, source = write_series(tmp_path, (200, 96, 96), "tyx")
    served(server, binding)
    report = stage(binding, SNAP, record, io, plan=series_plan({}), voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    array = zarr.open_array(tmp_path / "out" / "v0.zarr" / "raw" / "s0", mode="r")
    assert array.shape[0] > 64 and array.chunks == (1, PATCH, PATCH) and array.shards == (64, 4 * PATCH, 4 * PATCH)
    origin = report["volumes"][0]["levels"][0]["origin"]
    for sample in drawn(report):
        y, x = sample["starts"]["1"]
        frame = sample["plane"]["t"]
        staged = array[frame - origin["t"], y - origin["y"]:y - origin["y"] + PATCH, x - origin["x"]:x - origin["x"] + PATCH]
        assert np.array_equal(staged, source["raw"][frame, y:y + PATCH, x:x + PATCH])


def test_a_crop_of_frames_that_ends_at_the_last_frame_stages_and_reads_back(tmp_path, io, server):  # noqa: F811
    binding, record, source = write_series(tmp_path, (8, 8, 96, 96))   # one footprint along t: every crop is all of it
    served(server, binding)
    report = stage(binding, SNAP, record, io, plan=series_plan({"t": 8, "z": DEPTH}), voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    assert check_stage(tmp_path / "out")["ok"]
    sample = drawn(report)[0]
    assert [starts[0] for starts in sample["starts"].values()] == [0, 0]
    stack = read_stack(tmp_path / "out" / "v0.zarr", sample)
    for level in stack.levels:
        z, y, x = (start * level.factor for start in sample["starts"][str(level.factor)][1:])
        block = np.s_[z:z + DEPTH * level.factor, y:y + PATCH * level.factor, x:x + PATCH * level.factor]
        assert [np.array_equal(level.img[0, k], mean_3d(source["raw"][k][block], level.factor)) for k in range(8)] == [True] * 8


def test_a_levels_box_is_never_scaled_along_t():
    sample = {"plane": {}, "size": {"t": 2, "z": 2}, "centre_nm": [0, 0, 0], "levels": [1, 2], "patch": 4,
              "starts": {"1": [9, 10, 8, 8], "2": [9, 4, 2, 2]}}
    plan = stage_plan({"train": [sample]}, "tzyx", (12, 40, 40, 40), (1, 2), 4)
    assert plan.scaled == "zyx"
    assert [(level.origin["t"], level.extent["t"]) for level in plan.levels] == [(9, 2), (9, 2)]
    assert [(level.origin["z"], level.extent["z"]) for level in plan.levels] == [(10, 2), (8, 4)]
    assert all(level.shape[0] == 2 for level in plan.levels)


def frames_of(samples: dict[str, list[dict]]) -> dict[str, list[int]]:
    """Per split, the frames its crops start on, in the order they were first drawn from."""
    return {split: list(dict.fromkeys(sample["plane"].get("t", sample["starts"]["1"][0] if "t" in sample.get("size", {})
                                                          else None) for sample in drawn))
            for split, drawn in samples.items()}


def test_the_crops_of_a_frame_access_series_lie_on_as_few_frames_as_hold_them():
    # a volume file per time point: 100 frames of 8 × 64 × 64, a footprint of 8 × 32 × 32, four a frame
    counts = {"train": 12, "val": 3, "test": 3}
    gathered = rule({"z": DEPTH}, counts=counts, gather_frames=(0,))
    samples, selection = select_samples(gathered, "r", 0, "tzyx", (100, 8, 64, 64), NM, counts)
    assert {split: len(drawn) for split, drawn in samples.items()} == counts
    assert {split: len(frames) for split, frames in frames_of(samples).items()} == {"train": 3, "val": 1, "test": 1}
    assert {split: counts_["units"] for split, counts_ in selection.items()} == {"train": 3, "val": 1, "test": 1}
    spread, _ = select_samples(rule({"z": DEPTH}, counts=counts), "r", 0, "tzyx", (100, 8, 64, 64), NM, counts)
    assert len(frames_of(spread)["train"]) > 8 and "units" not in selection.get("none", {})
    # a larger count reads the frames of a smaller one and then more
    more = {"train": 24, "val": 3, "test": 3}
    larger, _ = select_samples(rule({"z": DEPTH}, counts=more, gather_frames=(0,)), "r", 0, "tzyx", (100, 8, 64, 64),
                               NM, more)
    assert larger["train"][:12] == samples["train"] and len(frames_of(larger)["train"]) == 6
    # an array without t reads `frame` as `file`: its crops are placed each by itself
    flat, selection = select_samples(gathered, "r", 0, "zyx", (8, 64, 64), NM, counts)
    assert all("units" not in counts_ for counts_ in selection.values())


def test_the_frames_of_a_movie_read_a_file_per_frame_are_filled_as_the_planes_of_a_stack():
    counts = {"train": 12, "val": 3, "test": 3}
    movie, _ = select_samples(rule({}, counts=counts, gather=(0,)), "r", 0, "tyx", (100, 64, 64), NM, counts)
    stack, _ = select_samples(rule({}, counts=counts, gather=(0,)), "r", 0, "zyx", (100, 64, 64), NM, counts)
    assert len(frames_of(movie)["train"]) == 3
    for split in counts:   # the same draws, a frame where the stack has a plane
        assert [(sample["plane"]["t"], sample["starts"]) for sample in movie[split]] == [
            (sample["plane"]["z"], sample["starts"]) for sample in stack[split]]
    # crops of eight frames lie on runs of frames
    runs, selection = select_samples(rule({"t": 8}, counts=counts, gather=(0,)), "r", 0, "tyx", (100, 64, 64), NM, counts)
    assert len(frames_of(runs)["train"]) == 3 and selection["train"]["units"] == 3
    # a series of planes that are files: a unit is one plane of one frame
    planes, selection = select_samples(rule({}, counts=counts, gather=(0,)), "r", 0, "tzyx", (30, 6, 64, 64), NM, counts)
    assert len({(sample["plane"]["t"], sample["plane"]["z"]) for sample in planes["train"]}) == 3


def test_two_splits_cut_along_y_read_the_same_frames():
    counts = {"train": 4, "val": 4, "test": 4}
    gathered = rule({}, levels=(1,), counts=counts, gather=(0,))
    samples, _ = select_samples(gathered, "r", 0, "tyx", (4, 640, 64), NM, counts)   # most footprints along y
    assert split_ranges("r/v0.zarr", {"t": 4, "y": 640, "x": 64}, {"t": 1, "y": 16, "x": 16}, SPLIT)[0] == "y"
    first = [frames[0] for frames in frames_of(samples).values()]
    assert len(set(first)) == 1


def test_under_labelled_a_frame_without_annotation_is_left_and_the_next_one_gives_the_crops(tmp_path, io, server):  # noqa: F811
    shape, counts = (40, 8, 64, 64), {"train": 4, "val": 2, "test": 2}
    order, _ = select_samples(rule({"z": DEPTH}, counts=counts, gather_frames=(0,)), "r", 0, "tzyx", shape, NM, counts)
    empty = frames_of(order)["train"][0]            # the first frame the train split would draw from
    labels = np.ones(shape, np.uint16)
    labels[empty] = 0
    log = tmp_path / "reads.log"
    binding, record, _ = write_series(tmp_path, shape, labels=labels, access="frame", log=str(log))
    served(server, binding)
    plan = series_plan({"z": DEPTH}, gather_frames=(0,), filters=({"name": "labelled"},))
    plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, samples=counts))
    report = stage(binding, SNAP, record, io, plan=plan, voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    volume = report["volumes"][0]
    kept = {sample["plane"]["t"] for sample in drawn(report)}
    assert empty not in kept and volume["selection"]["train"]["rejected"]["labelled"] >= 8
    assert volume["selection"]["train"]["staged"] == 4 and volume["access"] == "frame"
    # the reader was asked for no frame that holds no kept crop, the filter's tests of the empty one aside
    assert {int(line) for line in log.read_text().split()} == kept | {empty}


def test_labelled_keeps_a_crop_whose_only_annotation_is_in_its_last_frame():
    class Frames:
        """A t, z, y, x array that notes the frames read from it."""

        def __init__(self, data: np.ndarray):
            self.data, self.axes, self.shape, self.dtype, self.frames = data, "tzyx", data.shape, data.dtype, []

        def read(self, region: dict) -> np.ndarray:
            assert isinstance(region["t"], int)
            self.frames.append(region["t"])
            return self.data[region["t"], region["z"], region["y"], region["x"]]

    data = np.zeros((6, 8, 64, 64), np.uint8)
    data[4, 7, 20, 20] = 1   # the last plane of the last frame the crop's footprint covers
    raw, label = Frames(np.ones(data.shape, np.uint16)), Frames(data)
    keep = keeper(rule({"t": 3, "z": DEPTH}, filters=({"name": "labelled"},)), raw, [label])
    sample = {"plane": {}, "size": {"t": 3, "z": DEPTH}, "levels": [1, 2], "patch": PATCH, "centre_nm": [0, 0, 0],
              "starts": {"1": [2, 2, 8, 8], "2": [2, 0, 0, 0]}}
    assert keep(sample) is None and not raw.frames and sorted(set(label.frames)) == [2, 3, 4]
    data[4, 7, 20, 20] = 0
    assert keep(sample) == "labelled"


def test_crop_boxes_of_a_series_have_a_position_in_time(tmp_path):
    one = {"plane": {"t": 17}, "size": {"z": 2}, "centre_nm": [0, 0, 0], "levels": [1], "patch": 4,
           "starts": {"1": [3, 8, 8]}}
    eight = {"plane": {}, "size": {"t": 8, "z": 2}, "centre_nm": [0, 0, 0], "levels": [1, 2], "patch": 4,
             "starts": {"1": [20, 3, 8, 8], "2": [20, 1, 2, 2]}}
    assert write_crop_boxes(tmp_path / "crops", {"train": [one, eight]}, NM) == 3
    info = json.loads((tmp_path / "crops" / "info").read_text())
    assert info["dimensions"] == {"t": [1, ""], "z": [1e-9, "m"], "y": [1e-9, "m"], "x": [1e-9, "m"]}
    boxes = [struct.unpack("<8f", (tmp_path / "crops" / "by_id" / str(number)).read_bytes()[:32]) for number in (1, 2, 3)]
    assert [(box[0], box[4]) for box in boxes] == [(16.5, 17.5), (19.5, 27.5), (19.5, 27.5)]   # its frames, at every level
    assert (boxes[0][1], boxes[0][5]) == (2.5 * 300.0, 4.5 * 300.0)
    assert (tmp_path / "crops" / "spatial0" / "0_0_0_0").is_file()


def test_tensorize_checks_a_sample_of_frames_and_planes_by_the_name_of_the_axis(tmp_path, io, server):  # noqa: F811
    out, report, _ = staged_series(tmp_path, io, server, {"t": 3, "z": DEPTH})
    raw = open_pyramid(out / "v0.zarr" / "raw")
    for descriptor in drawn(report):
        sample = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "tzyx"})
        assert sample["img"].shape == (2, 1, 3, DEPTH, PATCH, PATCH) and sample["img"].dtype == np.float32
        assert sample["label/gt"].shape == (2, 3, DEPTH, PATCH, PATCH)
        assert sample["bbox"].shape == (2, 2, 4) and sample["pixel_size"].shape == (2, 4)
        first = descriptor["starts"]["1"][0]
        for index in range(2):
            assert sample["bbox"][index, :, 0].tolist() == [first, first + 2]      # its first and its last frame
            assert sample["pixel_size"][index].tolist() == [1.0, 300.0 * LEVELS[index], 8.0 * LEVELS[index], 8.0 * LEVELS[index]]
        assert sample["meta"]["sample_axes"] == "tzyx" and len(sample["meta"]["centre_nm"]) == 3
    assert any(info.origin["t"] > 0 for info in raw.levels)   # the staged box starts after frame 0
    spec = __import__("importlib").import_module("mia_harness.loader").load_snippet(
        TENSORIZERS, "muvit-nd", set(), {"axes": "tzyx"}, kind="tensorizers").describe({"axes": "tzyx"})
    check_sample(sample, spec, L=2, C=1, P=PATCH, D=DEPTH, T=3)
    with pytest.raises(ValueError, match="expected shape"):   # the frames and the depth exchanged
        check_sample(sample, spec, L=2, C=1, P=PATCH, D=3, T=DEPTH)


def test_a_crop_of_one_frame_is_one_voxel_along_t_with_its_frame_in_the_metadata(tmp_path, io, server):  # noqa: F811
    out, report, _ = staged_series(tmp_path, io, server, {"z": DEPTH})
    descriptor = drawn(report)[0]
    deep = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "zyx"})
    sample = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "tzyx"})
    assert sample["img"].shape == (2, 1, 1, DEPTH, PATCH, PATCH) and np.array_equal(sample["img"][:, :, 0], deep["img"])
    assert sample["label/gt"].shape == (2, 1, DEPTH, PATCH, PATCH)
    assert sample["meta"]["plane"] == {"t": descriptor["plane"]["t"]} and sample["meta"]["sample_axes"] == "zyx"
    # along t it is one voxel with no extent, as a plane is along z
    assert not sample["bbox"][:, :, 0].any() and not sample["pixel_size"][:, 0].any()
    assert np.array_equal(sample["bbox"][:, :, 1:], deep["bbox"])


def test_smoke_refuses_a_label_whose_frames_differ_from_its_raws(tmp_path, io):
    binding, record, _ = write_series(tmp_path, (6, 300, 300), "tyx", labels=np.zeros((5, 300, 300), np.uint16))
    found = smoke(binding, SNAP, record, io)
    assert not found["ok"] and "does not match raw 0" in found["errors"][0]


def test_crop_saves_pictures_from_several_frames_and_names_each_frame(tmp_path, io, server, monkeypatch):  # noqa: F811
    binding, record, source = write_series(tmp_path, (6, 2, 300, 300), labels=np.ones((6, 2, 300, 300), np.uint16))
    served(server, binding)
    report = crop(binding, SNAP, record, io, n=6, seed="s", round_id="i1-e1", batch=1, out=tmp_path / "crops")
    assert not report["errors"] and report["made"] == 6 and report["source_shapes"]["0"]["axes"] == "tzyx"
    planes = [json.loads(path.read_text())["plane"] for path in sorted((tmp_path / "crops").glob("*/crop.json"))]
    assert len({plane["t"] for plane in planes}) > 1 and all(0 <= plane["z"] < 2 for plane in planes)
    found = verify(tmp_path / "crops", binding)
    assert found["ok_count"] == 6, found


def test_describe_measures_a_series_on_planes_of_its_middle_frame_and_a_movie_on_frames(tmp_path, io):
    from mia_harness.describe import describe_arrays
    binding, record, _ = write_series(tmp_path, (6, 4, 300, 300))
    found = describe_arrays(binding, SNAP, record, io, planes=2)
    assert found["ok"], found["errors"]
    assert found["raw"][0]["plane"] == {"t": 3, "z": 2}
    assert [entry["plane"] for entry in found["labels"][0]["planes"]] == [{"t": 3, "z": 1}, {"t": 3, "z": 3}]
    (tmp_path / "movie").mkdir()
    binding, record, _ = write_series(tmp_path / "movie", (6, 300, 300), "tyx")
    found = describe_arrays(binding, SNAP, record, io, planes=2)
    assert found["ok"] and [entry["plane"] for entry in found["labels"][0]["planes"]] == [{"t": 1}, {"t": 4}]
