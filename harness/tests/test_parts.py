"""A stage reads and stores what its crops cover: a chunk holds the parts of it that crops cover and the fill
value beside them, and a read at the write asks for nothing the draws did not fetch."""
import dataclasses

import numpy as np
import pytest
import yaml
from rangeserver import server  # noqa: F401  (fixture)
from test_io import make_io  # noqa: F401  (fixture)
from test_smoke import SNAP, write
from test_stage import SPLIT, VOXEL, io, plan_input, served  # noqa: F401  (io: fixture)

from mia_harness import stage as stage_module
from mia_harness.check import check_stage
from mia_harness.plan import PlanRule, footprint, level_start, stage_plan
from mia_harness.provenance import VoxelAxis
from mia_harness.pyramid import NotStaged, block_mean, open_pyramid, write_pyramid
from mia_harness.scales import Scales
from mia_harness.stage import _ahead, stage


class Asked:
    """A reader over an array in memory that notes every voxel it is asked for. Once `closed`, a read of a voxel
    it was not asked for before fails: what a job's byte cap does once it is used up."""
    voxel_size_nm = None

    def __init__(self, data: np.ndarray, axes: str = "zyx", access: str = "chunk"):
        self.data, self.axes, self.shape, self.dtype, self.access = data, axes, data.shape, data.dtype, access
        self.asked = np.zeros(data.shape, bool)
        self.closed = False

    def read(self, region):
        index = tuple(region.get(axis, slice(None)) for axis in self.axes)
        assert not self.closed or self.asked[index].all(), f"a read of {region} asks for voxels no draw fetched"
        self.asked[index] = True
        return self.data[index]


def boxes(samples: dict[str, list[dict]], rule: PlanRule, shape: tuple[int, ...]) -> np.ndarray:
    """The raw voxels the crops cover at every level, as a mask over a zyx volume."""
    mask = np.zeros(shape, bool)
    deep = rule.size.get("z", 1) > 1
    for sample in (sample for split in samples.values() for sample in split):
        for factor in rule.levels:
            start = dict(zip(["z"] * deep + ["y", "x"], sample["starts"][str(factor)]))
            planes = (slice(start["z"] * factor, (start["z"] + rule.size["z"]) * factor) if deep
                      else sample["plane"]["z"])
            mask[planes, start["y"] * factor:(start["y"] + rule.patch) * factor,
                 start["x"] * factor:(start["x"] + rule.patch) * factor] = True
    return mask


def crop_at(rule: PlanRule, first: dict[str, int], shape: tuple[int, ...], voxel: dict[str, float]) -> dict:
    """The descriptor of a plane crop whose footprint starts at `first` (z, y, x), as the planner writes it."""
    footprints = footprint(rule, "zyx")
    extent = dict(zip("zyx", shape))
    return {"plane": {"z": first["z"]}, "levels": list(rule.levels), "patch": rule.patch,
            "centre_nm": [(first[axis] + footprints[axis] / 2) * voxel[axis] for axis in "yx"],
            "starts": {str(factor): [level_start(first[axis], footprints[axis], factor, rule.patch, extent[axis])
                                     for axis in "yx"] for factor in rule.levels}}


def written(array: Asked, samples: list[dict], rule: PlanRule, out, voxel=None):
    """The samples written as a raw pyramid of `array`, opened."""
    plan = stage_plan({"train": samples}, "zyx", array.shape, rule.levels, rule.patch)
    mia = {"kind": "raw", "plan": {"samples": {"train": samples}},
           "geometry": {"axes": "zyx", "raw_shape": list(array.shape)}}
    write_pyramid(array, out, plan=plan, voxel_size_nm=voxel or {"z": 300.0, "y": 8.0, "x": 8.0}, kind="raw",
                  coordinate_system="r.v0", mia=mia, downsampling_metadata={})
    return open_pyramid(out)


@pytest.mark.parametrize("levels, size", [((1,), {}), ((1, 2, 4), {}), ((1, 2), {"z": 4})])
def test_a_stage_asks_the_source_for_its_crops_boxes_and_no_other_voxel(tmp_path, io, server, monkeypatch,  # noqa: F811
                                                                        levels, size):
    shape = (40, 600, 700)
    b, r = write(tmp_path, shape)
    served(server, b)
    opened = []

    def recording(binding, snapshot, io):
        opened.append(Asked(np.arange(np.prod(shape), dtype=np.uint16).reshape(shape)))
        return [opened[-1]], []

    monkeypatch.setattr(stage_module, "open_arrays", recording)
    monkeypatch.setattr(stage_module, "GEOMETRY_SAMPLES", 100)   # every sample is read back against the source
    plan = plan_input(levels, 64, {"train": 12, "val": 4, "test": 4})
    plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size=size))
    rep = stage(b, SNAP, r, io, plan=plan, voxel=VOXEL, out=tmp_path / "out")
    assert rep["ok"], rep["errors"]
    assert rep["checks"]["geometry"]["samples"] == 20 and not rep["checks"]["geometry"]["mismatches"]
    samples = rep["volumes"][0]["samples"]
    covered = boxes(samples, plan.rule, shape)
    assert np.array_equal(opened[0].asked, covered) and 0 < covered.mean() < 0.5
    assert check_stage(tmp_path / "out")["ok"]


def test_a_chunk_two_crops_share_holds_both_parts_and_the_fill_value_beside_them(tmp_path):
    rule = PlanRule(seed=0, patch=64, levels=(1,), samples={}, split=SPLIT, channel_recipe=None)
    data = np.random.default_rng(0).integers(1, 255, (2, 300, 300), dtype=np.uint8)   # no zero: zero is the fill
    array = Asked(data)
    voxel = {"z": 300.0, "y": 8.0, "x": 8.0}
    crops = [crop_at(rule, {"z": 1, "y": y, "x": x}, data.shape, voxel) for y, x in ((10, 10), (40, 50), (150, 200))]
    p = written(array, crops, rule, tmp_path / "raw")
    origin = p.levels[0].origin
    level = np.asarray(p._arrays[0][...])[0]            # the level's one plane, chunks that were not planned as fill
    inside = boxes({"train": crops}, rule, data.shape)[1, origin["y"]:origin["y"] + level.shape[0],
                                                      origin["x"]:origin["x"] + level.shape[1]]
    source = data[1, origin["y"]:origin["y"] + level.shape[0], origin["x"]:origin["x"] + level.shape[1]]
    assert np.array_equal(level[inside], source[inside]) and not level[~inside].any()
    assert np.array_equal(array.asked, boxes({"train": crops}, rule, data.shape))
    for crop in crops:
        region = p.locate(0, crop)
        y, x = crop["starts"]["1"]
        assert np.array_equal(p.read(0, region), data[1, y:y + 64, x:x + 64])


@pytest.mark.parametrize("access", ["chunk", "plane"])
def test_the_write_asks_for_nothing_the_draws_did_not_fetch(tmp_path, access):
    """Two crops far apart on one plane and two that overlap: once the draws are over, and the job's byte cap with
    them, the write reads only what they fetched. An array read by whole planes fetched the box that spans the
    crops of a plane at its draws, what lies between them included."""
    rule = PlanRule(seed=0, patch=64, levels=(1, 2), samples={}, split=SPLIT, channel_recipe=None)
    data = np.random.default_rng(0).integers(1, 255, (3, 1000, 1000), dtype=np.uint8)
    array = Asked(data, access=access)
    voxel = {"z": 300.0, "y": 8.0, "x": 8.0}
    crops = [crop_at(rule, {"z": 1, "y": y, "x": x}, data.shape, voxel)
             for y, x in ((0, 0), (800, 850), (40, 30), (600, 100))]
    fetch = _ahead([array], rule, [Scales(array, "raw", "raw 0", [])])
    for crop in crops:
        fetch(crop)
    covered = boxes({"train": crops}, rule, data.shape)
    if access == "chunk":
        assert np.array_equal(array.asked, covered)
    else:   # the plane's one read spans its crops
        assert array.asked[1, :928, :978].all() and not array.asked[[0, 2]].any() and array.asked.sum() > covered.sum()
    array.closed = True
    p = written(array, crops, rule, tmp_path / "raw")
    for crop in crops:
        y, x = crop["starts"]["2"]
        assert np.array_equal(p.read(1, p.locate(1, crop)), block_mean(data[1, y * 2:(y + 64) * 2, x * 2:(x + 64) * 2], 2))


@pytest.mark.parametrize("access", ["chunk", "plane"])
def test_a_stage_that_met_the_byte_cap_writes_crops_that_lie_apart(tmp_path, make_io, server, access):  # noqa: F811
    """Through the job's io: a stage one byte short of what its plan reads keeps fewer crops and writes them."""
    b, r = write(tmp_path, (12, 600, 700))
    served(server, b)
    d = yaml.safe_load(b.read_text())
    d["raw"][0]["params"] |= {"lazy": True, "access": access}
    b.write_text(yaml.safe_dump(d))
    plan = plan_input((1, 2, 4), 64, {"train": 24})
    whole = make_io(cap=1 << 30)
    assert stage(b, SNAP, r, whole, plan=plan, voxel=VOXEL, out=tmp_path / "whole")["ok"]
    short = make_io(cap=whole.bytes_fetched - 1, staging="short-blocks")
    rep = stage(b, SNAP, r, short, plan=plan, voxel=VOXEL, out=tmp_path / "short")
    assert rep["ok"], rep["errors"]
    volume, = rep["volumes"]
    assert 0 < len(volume["samples"]["train"]) < 24 and volume["selection"]["train"]["ended"] == "byte_cap"
    assert volume["access"] == access and check_stage(tmp_path / "short")["ok"]


def test_a_crop_of_an_odd_size_is_read_where_it_was_written(tmp_path):
    """A crop's centre, written in nanometres, does not always give back the start of an odd size: a patch of 255
    at the levels 1 and 2 with a voxel of 0.7 nm and a footprint that starts at 134 is written from 262, and its
    centre says 261. The reader takes the starts the descriptor names."""
    rule = PlanRule(seed=0, patch=255, levels=(1, 2), samples={}, split=SPLIT, channel_recipe=None)
    data = np.random.default_rng(0).integers(1, 255, (2, 900, 900), dtype=np.uint8)
    voxel = {"z": 300.0, "y": 0.7, "x": 0.7}
    crop = crop_at(rule, {"z": 0, "y": 134, "x": 134}, data.shape, voxel)
    assert crop["starts"]["1"] == [262, 262]
    p = written(Asked(data), [crop], rule, tmp_path / "raw", voxel)
    assert np.array_equal(p.read(0, p.locate(0, crop)), data[0, 262:517, 262:517])
    with pytest.raises(NotStaged, match="y=-1, x=-1"):   # by its centre alone: a row and a column off
        p.locate(0, {**crop, "starts": None})


@pytest.mark.parametrize("patch, size", [(255, {}), (64, {"z": 5})])
def test_a_stage_of_crops_of_an_odd_size_reads_every_one_back(tmp_path, io, server, monkeypatch,  # noqa: F811
                                                              patch, size):
    """Of 300 crops with a patch of 255, or 5 planes deep, about two have a centre that gives another start."""
    shape = (40, 900, 900)
    b, r = write(tmp_path, shape)
    served(server, b)
    monkeypatch.setattr(stage_module, "GEOMETRY_SAMPLES", 1000)
    plan = plan_input((1, 2), patch, {"train": 300})
    plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size=size))
    thin = {"z": VoxelAxis(0.7, "record"), "y": VoxelAxis(0.7, "record"), "x": VoxelAxis(0.7, "record")}
    rep = stage(b, SNAP, r, io, plan=plan, voxel=thin, out=tmp_path / "out")
    assert rep["ok"], rep["errors"]
    assert rep["checks"]["geometry"]["samples"] > 250 and check_stage(tmp_path / "out")["ok"]


def test_the_intensity_sample_holds_no_fill(tmp_path, io, server):  # noqa: F811
    b, r = write(tmp_path, (5, 600, 700))
    np.save(tmp_path / "raw.npy", np.full((5, 600, 700), 7, np.uint16))
    served(server, b)
    rep = stage(b, SNAP, r, io, plan=plan_input((1, 2, 4), 64, {"train": 4}), voxel=VOXEL, out=tmp_path / "out")
    assert rep["ok"], rep["errors"]
    sample, = rep["volumes"][0]["intensity_sample"]
    assert sample and set(sample) == {7.0}


@pytest.mark.parametrize("gather", [(), (0,)])
def test_two_jobs_whose_reader_reports_another_access_keep_the_same_crops(tmp_path, io, server, gather):  # noqa: F811
    """A reader says `file` in a job that has to fetch its file and `plane` in one that finds it in the cache:
    where the crops fall follows the rule, never what the opened array reports."""
    b, r = write(tmp_path, (12, 600, 700))
    served(server, b)
    plan = plan_input((1, 2), 64, {"train": 16, "val": 4, "test": 4})
    plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, gather=gather))
    found = {}
    for access in ("file", "plane"):
        d = yaml.safe_load(b.read_text())
        d["raw"][0]["params"]["access"] = access
        b.write_text(yaml.safe_dump(d))
        rep = stage(b, SNAP, r, io, plan=plan, voxel=VOXEL, out=tmp_path / access)
        assert rep["ok"], rep["errors"]
        found[access], = rep["volumes"]
        assert found[access]["access"] == access
    assert found["file"]["samples"] == found["plane"]["samples"]
    assert ("selection" in found["file"]) == bool(gather)
    if gather:   # 16 train crops of footprints of 128 in planes that hold 4 by 5 of them: one plane
        assert found["file"]["selection"]["train"]["units"] == 1


def test_a_volume_short_of_its_crops_says_so_without_a_filter(tmp_path, io, server):  # noqa: F811
    """A volume with 12 places for a train crop, owed 40: the crops it kept and the count it was owed are in
    stage.json, so its weight is scaled as a filtered volume's is."""
    b, r = write(tmp_path, (5, 260, 260))
    served(server, b)
    rep = stage(b, SNAP, r, io, plan=plan_input((1, 2, 4), 64, {"train": 40}), voxel=VOXEL, out=tmp_path / "out")
    assert rep["ok"], rep["errors"]
    train = rep["volumes"][0]["selection"]["train"]
    assert train["wanted"] == 40 and train["staged"] == len(rep["volumes"][0]["samples"]["train"]) <= 12
    assert train["rejected"] == {"repeat": 40 - train["staged"]}
