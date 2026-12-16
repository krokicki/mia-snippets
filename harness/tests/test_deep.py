"""Crops with a size along z: staged with levels along z, checked, read back and tensorized on a buffer's axes."""
import dataclasses
import json
import shutil
import struct
from pathlib import Path

import numpy as np
import pytest
import yaml
import zarr
from rangeserver import server  # noqa: F401  (fixture)
from test_smoke import SNAP, write
from test_shard import written_chunks
from test_stage import VOXEL, io, plan_input, served  # noqa: F401  (io: fixture)

from mia_harness.check import check_stage
from mia_harness.png import sample_pngs
from mia_harness.shard import shard_file
from mia_harness.pyramid import open_pyramid, write_pyramid
from mia_harness.stage import _planned, keeper, stage
from mia_harness.tensorize import read_stack, tensorize

TENSORIZERS = Path(__file__).resolve().parents[2]      # the repo: tensorizers/<name>/ + WITHDRAWN.yaml
SHAPE = (64, 300, 300)
DEPTH, PATCH, LEVELS = 4, 16, (1, 2, 4)   # a footprint of 16 × 64 × 64: four along z, so the volume is cut there
COUNTS = {"train": 4, "val": 2, "test": 2}


def deep_plan(levels=LEVELS, counts=COUNTS, **more):
    plan = plan_input(levels, PATCH, counts)
    return dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size={"z": DEPTH}, **more))


@pytest.fixture
def staged(tmp_path, io, server):  # noqa: F811
    binding, record = write(tmp_path, SHAPE, SHAPE)
    source = {name: np.load(tmp_path / f"{name}.npy") for name in ("raw", "label")}
    served(server, binding)
    report = stage(binding, SNAP, record, io, plan=deep_plan(), voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    return tmp_path / "out", report, source


def mean_3d(block: np.ndarray, factor: int) -> np.ndarray:
    """The factor³ block mean of a (D, H, W) block, rounded to its integer type."""
    d, h, w = (n // factor for n in block.shape)
    return np.rint(block.reshape(d, factor, h, factor, w, factor).mean(axis=(1, 3, 5), dtype=np.float64)).astype(block.dtype)


def test_a_deep_stage_reads_back_as_the_source_at_every_level(staged):
    out, report, source = staged
    volume = report["volumes"][0]
    assert check_stage(out)["ok"]
    samples = [sample for split in volume["samples"].values() for sample in split]
    assert len(samples) == 8 and all(sample["size"] == {"z": DEPTH} and sample["plane"] == {} for sample in samples)
    for sample in samples:
        stack = read_stack(out / "v0.zarr", sample)
        assert stack.axes == "zyx"
        centres = []
        for level in stack.levels:
            factor = level.factor
            z, y, x = (start * factor for start in sample["starts"][str(factor)])
            block = np.s_[z:z + DEPTH * factor, y:y + PATCH * factor, x:x + PATCH * factor]
            assert level.img.shape == (1, DEPTH, PATCH, PATCH)
            assert np.array_equal(level.img[0], mean_3d(source["raw"][block], factor))
            nearest = (factor - 1) // 2
            assert np.array_equal(level.labels["gt"], source["label"][block][nearest::factor, nearest::factor, nearest::factor])
            centres.append((z + DEPTH * factor / 2) * VOXEL["z"].nm)
        assert centres == [sample["centre_nm"][0]] * len(LEVELS)   # the levels share a centre along z


def test_a_deep_stage_writes_a_chunk_per_plane_and_only_the_planned_ones(staged):
    out, report, _ = staged
    raw = open_pyramid(out / "v0.zarr" / "raw")
    volume = report["volumes"][0]
    assert [level["scale_nm"]["z"] for level in volume["levels"]] == [300.0, 600.0, 1200.0]   # z is scaled too
    for level, info in enumerate(raw.levels):
        array = raw._arrays[level]
        assert array.chunks == (1, PATCH, PATCH)
        written = written_chunks(out / "v0.zarr" / "raw" / info.path, array)
        planned = set()
        for split in volume["samples"].values():
            for sample in split:
                region = raw.locate(level, sample)
                planned |= {(z, y, x) for z in range(region["z"].start, region["z"].stop)
                            for y in range(region["y"].start // PATCH, (region["y"].stop - 1) // PATCH + 1)
                            for x in range(region["x"].start // PATCH, (region["x"].stop - 1) // PATCH + 1)}
        assert written == planned and len(written) < int(np.prod([-(-n // c) for n, c in zip(array.shape, array.chunks)]))


def shard_of_a_middle_plane(staged) -> tuple[Path, Path]:
    """The staged artifact and the file of the shard that holds a middle plane of a train sample at level 1."""
    out, report, _ = staged
    raw = open_pyramid(out / "v0.zarr" / "raw")
    sample = report["volumes"][0]["samples"]["train"][0]
    region = raw.locate(1, sample)
    middle = (region["z"].start + 1, region["y"].start // PATCH, region["x"].start // PATCH)
    count = tuple(s // c for s, c in zip(raw._arrays[1].shards, raw._arrays[1].chunks))
    file = shard_file(out / "v0.zarr" / "raw" / raw.levels[1].path, tuple(i // n for i, n in zip(middle, count)))
    return out, file


@pytest.mark.parametrize("damage", ["removed", "cut short"])
def test_a_shard_that_is_missing_or_incomplete_fails_check_stage(staged, damage):
    out, file = shard_of_a_middle_plane(staged)
    if damage == "removed":
        file.unlink()
    else:
        file.write_bytes(file.read_bytes()[:-1])
    result = check_stage(out)
    assert not result["ok"] and any("not staged" in error for error in result["errors"])


def test_a_crop_64_planes_deep_in_one_column_of_shards_is_at_most_two_files_per_level(tmp_path, io, server):  # noqa: F811
    shape = (200, 250, 250)   # four chunks across, so one column of shards
    binding, record = write(tmp_path, shape, shape)
    served(server, binding)
    plan = plan_input((1,), 64, {"train": 3})
    plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size={"z": 64}))
    report = stage(binding, SNAP, record, io, plan=plan, voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    for group in ("raw", "labels/gt"):
        pyramid = open_pyramid(tmp_path / "out" / "v0.zarr" / group)
        array = pyramid._arrays[0]
        assert array.chunks == (1, 64, 64) and array.shards[0] == 64
        assert all(size <= shard for size, shard in zip(array.shape[1:], array.shards[1:]))   # one shard across
        files = {path for path in (tmp_path / "out" / "v0.zarr" / group / "s0" / "c").rglob("*") if path.is_file()}
        assert len(files) == -(-array.shape[0] // 64)
        for sample in report["volumes"][0]["samples"]["train"]:
            region = pyramid.locate(0, sample)
            assert region["z"].stop - region["z"].start == 64
            assert len({z // 64 for z in range(region["z"].start, region["z"].stop)}) <= 2


def test_no_two_splits_of_a_deep_stage_share_a_voxel(staged):
    _, report, _ = staged
    covered: dict[str, set[int]] = {}
    for split, samples in report["volumes"][0]["samples"].items():
        covered[split] = {z for sample in samples for factor in LEVELS
                          for z in range(sample["starts"][str(factor)][0] * factor,
                                         (sample["starts"][str(factor)][0] + DEPTH) * factor)}
    assert all(covered.values())
    assert not covered["train"] & covered["val"] and not covered["train"] & covered["test"] and not covered["val"] & covered["test"]


def test_crop_boxes_of_a_deep_sample_span_what_each_level_covers(staged):
    out, report, _ = staged
    info = json.loads((out / "v0-crops" / "info").read_text())
    assert list(info["dimensions"]) == ["z", "y", "x"]
    sample = report["volumes"][0]["samples"]["train"][0]
    spans = set()
    for path in (out / "v0-crops" / "by_id").iterdir():
        low_z, _, _, high_z, _, _ = struct.unpack("<6f", path.read_bytes()[:24])
        spans.add((low_z, high_z))
    for factor in LEVELS:
        start = sample["starts"][str(factor)][0] * factor
        assert ((start - 0.5) * 300.0, (start + DEPTH * factor - 0.5) * 300.0) in spans


def test_muvit_nd_gives_a_deep_sample_the_axes_z_y_x(staged):
    out, report, _ = staged
    raw = open_pyramid(out / "v0.zarr" / "raw")
    samples = [sample for split in report["volumes"][0]["samples"].values() for sample in split]
    assert any(info.origin["z"] > 0 for info in raw.levels)   # the staged box starts above plane 0 at some level
    for descriptor in samples:
        sample = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "zyx"})
        assert sample["img"].shape == (3, 1, DEPTH, PATCH, PATCH) and sample["img"].dtype == np.float32
        assert sample["label/gt"].shape == (3, DEPTH, PATCH, PATCH) and sample["label/gt"].dtype == np.int32
        assert sample["bbox"].shape == (3, 2, 3) and sample["pixel_size"].shape == (3, 3)
        for index, factor in enumerate(LEVELS):
            start = descriptor["starts"][str(factor)][0]
            # the centres of the first and the last voxel, in the source volume's coordinates
            first = (start * factor + (factor - 1) / 2) * 300.0
            last = ((start + DEPTH - 1) * factor + (factor - 1) / 2) * 300.0
            assert sample["bbox"][index, :, 0].tolist() == [first, last]
            assert sample["pixel_size"][index].tolist() == [300.0 * factor, 8.0 * factor, 8.0 * factor]
        assert sample["meta"]["axes"] == "zyx" and sample["meta"]["sample_axes"] == "zyx"


def test_a_tensorizer_that_describes_no_depth_is_refused_a_sample_with_a_size(staged):
    out, report, _ = staged
    descriptor = report["volumes"][0]["samples"]["train"][0]
    with pytest.raises(ValueError, match="describes no D or T"):
        tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-2d", {})
    with pytest.raises(ValueError, match="describes no D or T"):   # a deep sample in a buffer whose axes are y, x
        tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "yx"})


def test_the_picture_of_a_deep_sample_is_its_middle_plane(staged, tmp_path):
    out, report, _ = staged
    sample = tensorize(out / "v0.zarr", report["volumes"][0]["samples"]["train"][0], TENSORIZERS, "muvit-nd",
                       {"axes": "zyx"})
    (tmp_path / "png").mkdir()
    names = sample_pngs(sample, tmp_path / "png")
    assert sorted(names) == sorted([f"img-{i}.png" for i in range(3)] + [f"label-gt-{i}.png" for i in range(3)])


@pytest.fixture
def staged_planes(tmp_path, io, server):  # noqa: F811
    binding, record = write(tmp_path, (5, 600, 700), (5, 600, 700))
    served(server, binding)
    report = stage(binding, SNAP, record, io, plan=plan_input((1, 2, 4), 64, {"train": 4, "val": 1, "test": 1}),
                   voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    return tmp_path / "out", report


def test_muvit_nd_on_the_axes_y_x_is_muvit_2d_value_for_value(staged_planes):
    out, report = staged_planes
    recipes = [{}, {"channels": {"op": "replicate"}}, {"normalize": "none"}, {"range": [5, 95], "clip": False},
               {"stats": {"lo": [10.0], "hi": [40000.0]}, "scope": "volume"}]
    for descriptor in [sample for split in report["volumes"][0]["samples"].values() for sample in split]:
        for params in recipes:
            old = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-2d", params)
            new = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {**params, "axes": "yx"})
            default = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", params)   # axes default to y, x
            for key in old:
                if key == "meta":
                    continue
                for sample in (new, default):
                    assert sample[key].dtype == old[key].dtype and np.array_equal(sample[key], old[key], equal_nan=True)
            assert set(new) == set(old)


def test_a_plane_in_a_buffer_with_the_axes_z_y_x_is_one_voxel_along_z(staged_planes):
    out, report = staged_planes
    descriptor = report["volumes"][0]["samples"]["train"][0]
    plane = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-2d", {})
    sample = tensorize(out / "v0.zarr", descriptor, TENSORIZERS, "muvit-nd", {"axes": "zyx"})
    assert sample["img"].shape == (3, 1, 1, 64, 64) and np.array_equal(sample["img"][:, :, 0], plane["img"])
    assert sample["label/gt"].shape == (3, 1, 64, 64) and np.array_equal(sample["label/gt"][:, 0], plane["label/gt"])
    assert np.array_equal(sample["bbox"][:, :, 1:], plane["bbox"]) and not sample["bbox"][:, :, 0].any()
    assert np.array_equal(sample["pixel_size"][:, 1:], plane["pixel_size"]) and not sample["pixel_size"][:, 0].any()
    assert sample["meta"]["sample_axes"] == "yx"


class Counting:
    """An array that counts the planes read from it."""

    def __init__(self, data: np.ndarray):
        self.data, self.axes, self.shape, self.dtype, self.read_planes = data, "zyx", data.shape, data.dtype, []

    def read(self, region: dict) -> np.ndarray:
        self.read_planes.append(region["z"])
        return self.data[region["z"], region["y"], region["x"]]


def test_labelled_keeps_a_deep_crop_annotated_on_the_last_plane_of_its_footprint_only():
    rule = deep_plan(levels=(1, 2), filters=({"name": "labelled"},)).rule
    raw = Counting(np.ones((40, 100, 100), np.uint16))
    data = np.zeros((40, 100, 100), np.uint8)
    data[15, 40, 40] = 1   # the last plane a crop whose coarsest level starts at plane 8 covers (8 planes at factor 2)
    label = Counting(data)
    keep = keeper(rule, raw, [label])
    sample = {"plane": {}, "size": {"z": DEPTH}, "levels": [1, 2], "patch": PATCH, "centre_nm": [0, 0, 0],
              "starts": {"1": [10, 40, 40], "2": [4, 12, 12]}}
    assert keep(sample) is None and not raw.read_planes
    # a plane, then boxes that double in depth; the first box of an array is compared with its end planes read alone
    assert label.read_planes == [8, slice(9, 11), 9, 10, slice(11, 15), 15]
    label.read_planes.clear()
    data[15, 40, 40], data[9, 30, 30] = 0, 1
    assert keep(sample) is None and label.read_planes == [8, slice(9, 11)]   # no box past the one that settles it
    data[9, 30, 30] = 0
    assert keep(sample) == "labelled"


def test_a_deep_crop_of_a_plane_reader_is_read_by_its_window():
    """jrc-mus-heart-4 (2026-12-15): four small label crops on a 9038 x 18005 grid, read by whole planes. Each plane
    of a deep crop is looked at once, so each rejected draw built 128 whole planes to test a window of each, and the
    stage job met its time limit."""
    rule = deep_plan(levels=(1, 2), filters=({"name": "labelled"}, {"name": "content"})).rule
    raw = Counting(np.random.default_rng(0).integers(0, 255, (40, 100, 100), dtype=np.uint8))
    label = Counting(np.zeros((40, 100, 100), np.uint8))
    raw.access = label.access = "plane"
    raw.regions, label.regions = [], []
    for array in (raw, label):
        array.read = lambda region, array=array: (array.regions.append((region["y"], region["x"])),
                                                  array.data[region["z"], region["y"], region["x"]])[1]
    keep = keeper(rule, raw, [label])
    sample = {"plane": {}, "size": {"z": DEPTH}, "levels": [1, 2], "patch": PATCH, "centre_nm": [0, 0, 0],
              "starts": {"1": [10, 40, 40], "2": [4, 12, 12]}}
    assert keep(sample) == "labelled"
    assert set(label.regions) == {(slice(24, 56), slice(24, 56))} and not raw.regions   # its footprint only
    label.data[8, 30, 30] = 1
    assert keep(sample) is None
    assert set(raw.regions) == {(slice(40, 56), slice(40, 56))}                         # its full-resolution box


DEEP_SAMPLE = {"plane": {}, "size": {"z": DEPTH}, "levels": [1, 2], "patch": PATCH, "centre_nm": [0, 0, 0],
               "starts": {"1": [10, 40, 40], "2": [4, 12, 12]}}   # planes 10..13 at level 1, 8..15 at level 2


def written(tmp_path, array, kind: str):
    """The levels `write_pyramid` stores of DEEP_SAMPLE on `array`."""
    rule = deep_plan(levels=(1, 2)).rule
    plan = _planned(array, {"train": [DEEP_SAMPLE]}, rule)[1]
    write_pyramid(array, tmp_path / kind, plan=plan, voxel_size_nm={"z": 1.0, "y": 1.0, "x": 1.0}, kind=kind,
                  coordinate_system="r.v0", mia={}, downsampling_metadata={})
    group = zarr.open_group(tmp_path / kind, mode="r")
    return group["s0"][:], group["s1"][:]


def test_a_deep_stage_asks_a_chunk_reader_for_a_box_not_for_each_plane(tmp_path):
    """figshare-13122509 (2026-12-15): labels in chunks of 256 voxels a side, 25 of them under one plane of a crop's
    footprint and more than the reader keeps decoded. Asked for the crop a plane at a time, the reader decoded them
    again for every plane: ten minutes a crop."""
    raw = Counting(np.random.default_rng(0).integers(0, 255, (40, 100, 100), dtype=np.uint8))
    raw.access = "chunk"
    fine, coarse = written(tmp_path, raw, "raw")
    # each level's column of chunks is one box; the first box of the array is compared with its end planes
    assert raw.read_planes == [slice(10, 14), 10, 13, slice(8, 16)]
    np.testing.assert_array_equal(fine, raw.data[10:14, 40:56, 40:56])
    np.testing.assert_array_equal(coarse, mean_3d(raw.data[8:16, 24:56, 24:56], 2))


def test_a_deep_stage_reads_of_a_label_only_the_planes_it_stores(tmp_path):
    label = Counting(np.random.default_rng(1).integers(0, 9, (40, 100, 100), dtype=np.uint8))
    label.access = "chunk"
    fine, coarse = written(tmp_path, label, "label")
    assert label.read_planes == [slice(10, 14), 10, 13, slice(8, 16, 2)]   # a level of factor 2 keeps every other plane
    np.testing.assert_array_equal(fine, label.data[10:14, 40:56, 40:56])
    np.testing.assert_array_equal(coarse, label.data[8:16:2, 24:56:2, 24:56:2])


@pytest.mark.parametrize("answer", ["reversed", "refused"])
def test_a_reader_whose_box_is_not_its_planes_is_read_a_plane_at_a_time(tmp_path, answer):
    class Odd(Counting):
        def read(self, region: dict) -> np.ndarray:
            block = super().read(region)
            if isinstance(region["z"], slice) and answer == "refused":
                raise TypeError("z must be a whole number")
            return block[::-1] if isinstance(region["z"], slice) else block

    raw = Odd(np.random.default_rng(0).integers(0, 255, (40, 100, 100), dtype=np.uint8))
    raw.access = "chunk"
    fine, coarse = written(tmp_path, raw, "raw")
    np.testing.assert_array_equal(fine, raw.data[10:14, 40:56, 40:56])
    np.testing.assert_array_equal(coarse, mean_3d(raw.data[8:16, 24:56, 24:56], 2))
    assert [z for z in raw.read_planes if isinstance(z, slice)] == [slice(10, 14)]   # asked once, never again


@pytest.mark.parametrize("shape,cut", [((9, 300, 300), "z"), ((1, 700, 300), "y")])
def test_a_plane_stage_cuts_a_stack_along_z_and_a_single_image_along_y(tmp_path, io, server, shape, cut):  # noqa: F811
    binding, record = write(tmp_path, shape)
    served(server, binding)
    source = np.load(tmp_path / "raw.npy")
    report = stage(binding, SNAP, record, io, plan=plan_input((1, 2), 64, {"train": 6, "val": 3, "test": 3}),
                   voxel=VOXEL, out=tmp_path / "out")
    assert report["ok"], report["errors"]
    samples = report["volumes"][0]["samples"]
    assert all(samples.values())   # every split draws from the volume, a single image too
    # what each split reads along the cut axis: its planes, or the rows of every level
    spans = {split: {(sample["plane"]["z"] if cut == "z" else row)
                     for sample in drawn for factor in (1, 2)
                     for row in range(sample["starts"][str(factor)][0] * factor,
                                      (sample["starts"][str(factor)][0] + 64) * factor)}
             for split, drawn in samples.items()}
    assert not spans["train"] & spans["val"] and not spans["train"] & spans["test"] and not spans["val"] & spans["test"]
    if cut == "z":   # a run of planes per split: 5, 2 and 2 of the 9
        assert sorted(max(planes) - min(planes) < count for planes, count in zip(spans.values(), (2, 5, 2)))
    sample = samples["train"][0]
    y, x = sample["starts"]["1"]
    stack = read_stack(tmp_path / "out" / "v0.zarr", sample)
    assert np.array_equal(stack.levels[0].img[0], source[sample["plane"]["z"], y:y + 64, x:x + 64])
    assert check_stage(tmp_path / "out")["ok"]
