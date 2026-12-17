import dataclasses
import json

import pytest

from mia_harness import plan
from mia_harness.plan import (PlanRule, footprint, level_start, load_plan, planned_bytes, room_per_split,
                              select_samples, share_out, split_ranges, stage_plan, start_index)
from mia_harness.sample import overlap_frac

RULE = PlanRule(seed=0, patch=64, levels=(1, 2, 4), samples={"train": 10, "val": 3, "test": 3},
                split={"policy": "fractions", "fractions": {"train": 0.6, "val": 0.2, "test": 0.2}, "seed": 0},
                channel_recipe=None)
VOX = {"z": 300.0, "y": 10.0, "x": 10.0}


def test_digest_is_stable_and_record_local():
    assert RULE.digest() == PlanRule(**{**RULE.__dict__}).digest()
    assert RULE.digest() != PlanRule(**{**RULE.__dict__, "seed": 1}).digest()


EIGHTY = {"policy": "fractions", "fractions": {"train": 0.8, "val": 0.1, "test": 0.1}, "seed": 0}


def test_split_ranges_golden():   # part B asserts the same numbers in tests/test_buffers_register.py
    """One cut along the axis that holds the most footprints: planes of a stack in runs, a thin volume and a single
    image along y, each split at least one footprint, the tail in the last range."""
    stack = split_ranges("r/v0.zarr", {"z": 10, "y": 600, "x": 700}, {"z": 1, "y": 256, "x": 256}, RULE.split)
    assert stack == ("z", {"test": (6, 8), "train": (0, 6), "val": (8, 10)})
    thin = split_ranges("r/v0.zarr", {"z": 100, "y": 2048, "x": 2048}, {"z": 64, "y": 512, "x": 512}, EIGHTY)
    assert thin == ("y", {"test": (1024, 1536), "train": (0, 1024), "val": (1536, 2048)})   # 4 footprints: 2, 1, 1
    image = split_ranges("r/v0.zarr", {"y": 2100, "x": 2048}, {"y": 256, "x": 256}, EIGHTY)
    assert image == ("y", {"test": (1536, 1792), "train": (0, 1536), "val": (1792, 2100)})   # 8: 6, 1, 1 and the tail


def test_a_volume_under_three_footprints_goes_whole_to_one_split_and_a_smaller_one_to_none():
    small = {"y": 600, "x": 600}, {"y": 256, "x": 256}
    assert split_ranges("r/v0.zarr", *small, RULE.split) == ("y", {"test": (0, 0), "train": (0, 600), "val": (0, 0)})
    assert split_ranges("r/v1.zarr", *small, RULE.split) == ("y", {"test": (0, 600), "train": (0, 0), "val": (0, 0)})
    none = split_ranges("r/v0.zarr", {"y": 200, "x": 200}, {"y": 256, "x": 256}, RULE.split)
    assert none == ("y", {"test": (0, 0), "train": (0, 0), "val": (0, 0)})


def test_holdout_is_all_test():
    held = split_ranges("r/v0.zarr", {"z": 10, "y": 600, "x": 700}, {"z": 1, "y": 256, "x": 256},
                        {**RULE.split, "policy": "holdout"})
    assert held == ("z", {"test": (0, 10), "train": (0, 0), "val": (0, 0)})


def test_the_order_fractions_are_written_in_changes_nothing():
    """A rule's digest sorts its keys, so rules that differ in that order alone have one artifact id: one cut too."""
    shape, voxels = (40, 600, 700), VOX
    for names in (("train", "val", "test"), ("test", "val", "train"), ("val", "train", "test")):
        split = {**RULE.split, "fractions": {name: RULE.split["fractions"][name] for name in names}}
        rule = dataclasses.replace(RULE, split=split)
        assert rule.digest() == RULE.digest()
        assert split_ranges("r/v0.zarr", {"z": 40, "y": 600, "x": 700}, footprint(rule, "zyx"), split) == split_ranges(
            "r/v0.zarr", {"z": 40, "y": 600, "x": 700}, footprint(RULE, "zyx"), RULE.split)
        assert select_samples(rule, "r", 0, "zyx", shape, voxels, COUNTS) == select_samples(
            RULE, "r", 0, "zyx", shape, voxels, COUNTS)


COUNTS = {"train": 10, "val": 3, "test": 3}


def test_level_start_keeps_every_level_inside_the_coarsest():
    """`start_index` alone puts level 4 of a 2-plane crop at [1, 4, 5] on planes 8 to 15 when its coarsest level is
    on planes 10 to 19; moved, it is on 12 to 19. A level whose grid has no start inside has none."""
    assert start_index(15.0, 1.0, 4, 2, 40) * 4 == 8
    assert level_start(10, 10, 4, 2, 40) == 3
    assert level_start(5, 10, 4, 2, 40) is None   # planes 5 to 14 hold no 8 planes that start on a multiple of 4
    assert (level_start(0, 6, 1, 3, 6), level_start(0, 6, 2, 3, 6)) == (2, 0)   # 3 planes at [1, 2]: planes 2 to 4
    moved = 0
    for levels in [(1, 2), (1, 2, 4), (1, 2, 4, 8), (1, 3), (1, 2, 3), (1, 4, 5), (1, 2, 5, 6)]:
        coarsest, twos = max(levels), all(factor & (factor - 1) == 0 for factor in levels)
        for size in range(1, 10):
            covered = size * coarsest
            for extent in range(covered, covered + 2 * coarsest + 2):
                for first in range(0, extent - covered + 1, coarsest):
                    for factor in levels:
                        start = level_start(first, covered, factor, size, extent)
                        if start is None:
                            assert not twos
                            continue
                        low, high = start * factor, (start + size) * factor
                        assert first <= low and high <= first + covered
                        off = abs((low + high) / 2 - (first + covered / 2)) / factor
                        moved += start != start_index(first + covered / 2, 1.0, factor, size, extent)
                        assert off <= 0.5 if twos else off < 1
                        assert not twos or start == start_index(first + covered / 2, 1.0, factor, size, extent)
    assert moved   # the factors that are not powers of two needed it


def test_start_index_rounds_then_clamps():
    assert start_index(3000.0, 10.0, 1, 64, 600) == 268 and start_index(3000.0, 10.0, 2, 64, 600) == 118
    assert start_index(0.0, 10.0, 1, 64, 600) == 0 and start_index(1e9, 10.0, 4, 64, 600) == 150 - 64


def test_room_per_split_counts_footprints_and_is_zero_for_a_volume_under_one():
    # 10 planes cut 6, 2, 2, each plane 2 × 2 footprints of 256
    assert room_per_split(RULE, "r", 0, "zyx", (10, 600, 700)) == {"test": 8, "train": 24, "val": 8}
    assert room_per_split(RULE, "r", 0, "yx", (200, 200)) == {"test": 0, "train": 0, "val": 0}   # footprint 256


def test_share_out_follows_room_and_only_adds():
    planes = [{"train": 6, "val": 2, "test": 2}, {"train": 60, "val": 20, "test": 20},
              {"train": 0, "val": 0, "test": 0}]
    rule = PlanRule(**{**RULE.__dict__, "samples": {"train": 1100, "val": 3, "test": 3}})
    shares = share_out(rule, "r", planes)
    assert [sum(s[name] for s in shares) for name in ("train", "val", "test")] == [1100, 3, 3]
    assert shares[2] == {"train": 0, "val": 0, "test": 0}
    assert 60 <= shares[0]["train"] <= 140   # 1/11 of 1100
    more = share_out(PlanRule(**{**RULE.__dict__, "samples": {"train": 2200, "val": 3, "test": 3}}), "r", planes)
    assert all(m["train"] >= s["train"] for m, s in zip(more, shares))
    assert share_out(rule, "r", [planes[2]]) == [{"train": 0, "val": 0, "test": 0}]   # nothing fits: no crops


def test_derive_is_deterministic_and_a_prefix():
    a = select_samples(RULE, "r", 0, "zyx", (10, 600, 700), VOX, COUNTS)[0]
    assert a == select_samples(RULE, "r", 0, "zyx", (10, 600, 700), VOX, COUNTS)[0]
    assert len(a["train"]) == 10 and set(a) == {"train", "val", "test"}
    more = select_samples(RULE, "r", 0, "zyx", (10, 600, 700), VOX, {**COUNTS, "train": 25})[0]
    assert more["train"][:10] == a["train"] and len(more["train"]) == 25
    for s in a["train"]:
        assert set(s["starts"]) == {"1", "2", "4"}


def covered(sample: dict, rule: PlanRule, axes: str, factor: int) -> dict[str, tuple[int, int]]:
    """The raw voxels a sample's level reads, per axis but c."""
    sizes = {axis: rule.patch if axis in "yx" else sample.get("size", {}).get(axis, 1) for axis in axes if axis != "c"}
    placed = [axis for axis in sizes if axis in "yx" or axis in sample.get("size", {})]
    out = {}
    for axis in sizes:
        if axis in placed:
            start = sample["starts"][str(factor)][placed.index(axis)]
            out[axis] = (start * factor, (start + sizes[axis]) * factor)
        else:
            out[axis] = (sample["plane"][axis], sample["plane"][axis] + 1)
    return out


def test_no_level_of_a_crop_reads_outside_its_splits_range():
    """The registry cuts `<record>/<volume path>` (v<i>.zarr) the same way; a sample outside its range would leak."""
    deep = dataclasses.replace(RULE, levels=(1, 2), size={"z": 8})
    odd = dataclasses.replace(RULE, levels=(1, 2, 3), size={"z": 3})
    for rule, shape in ((RULE, (10, 600, 700)), (RULE, (1, 1100, 700)), (deep, (40, 600, 700)), (deep, (100, 300, 300)),
                        (odd, (60, 800, 800))):
        for volume in (0, 1):
            extents = dict(zip("zyx", shape))
            axis, ranges = split_ranges(f"r/v{volume}.zarr", extents, footprint(rule, "zyx"), rule.split)
            derived = select_samples(rule, "r", volume, "zyx", shape, VOX, {"train": 40, "val": 10, "test": 10})[0]
            for split, samples in derived.items():
                assert samples
                for sample in samples:
                    for factor in rule.levels:
                        box = covered(sample, rule, "zyx", factor)
                        assert ranges[split][0] <= box[axis][0] and box[axis][1] <= ranges[split][1]
                        assert all(0 <= low and high <= extents[a] for a, (low, high) in box.items())
                        coarse = covered(sample, rule, "zyx", max(rule.levels))
                        assert all(coarse[a][0] <= box[a][0] and box[a][1] <= coarse[a][1] for a in box)


def test_a_volume_one_footprint_deep_gives_every_split_crops():
    """100 planes hold one 8-plane crop at [1, 2, 4, 8]; the volume is cut along x and every split uses its depth."""
    deep = dataclasses.replace(RULE, levels=(1, 2, 4, 8), size={"z": 8}, patch=16)
    axis, ranges = split_ranges("r/v0.zarr", {"z": 100, "y": 600, "x": 700}, footprint(deep, "zyx"), deep.split)
    assert footprint(deep, "zyx") == {"z": 64, "y": 128, "x": 128} and axis == "x"
    drawn = select_samples(deep, "r", 0, "zyx", (100, 600, 700), VOX, COUNTS)[0]
    assert all(drawn.values())
    sample = drawn["train"][0]
    assert sample["plane"] == {} and sample["size"] == {"z": 8}
    assert len(sample["centre_nm"]) == 3 and all(len(start) == 3 for start in sample["starts"].values())


def test_a_rule_with_an_empty_size_is_the_rule_without_one():
    sized = dataclasses.replace(RULE, size={})
    assert "size" not in RULE.document() and sized.digest() == RULE.digest()
    assert dataclasses.replace(RULE, size={"z": 8}).document()["size"] == {"z": 8}
    assert dataclasses.replace(RULE, size={"z": 8}).digest() != RULE.digest()
    with pytest.raises(ValueError, match="lacks"):
        select_samples(dataclasses.replace(RULE, size={"z": 8}), "r", 0, "yx", (600, 700), VOX, COUNTS)


def test_a_draw_whose_level_cannot_fit_gives_no_crop():
    odd = dataclasses.replace(RULE, levels=(1, 4, 5), size={"z": 2}, patch=8,
                              split={**RULE.split, "fractions": {"train": 1.0}})
    samples, selection = select_samples(odd, "r", 0, "zyx", (40, 40, 40), VOX, {"train": 200})
    assert selection["train"]["rejected"].get("levels") and len(samples["train"]) < 200
    for sample in samples["train"]:
        for factor in (1, 4):
            z = sample["starts"][str(factor)][0]
            assert sample["starts"]["5"][0] * 5 <= z * factor and (z + 2) * factor <= (sample["starts"]["5"][0] + 2) * 5


def test_crops_are_random_inside_the_volume_on_their_splits_planes():
    wanted = {"train": 400, "val": 50, "test": 50}   # far over the 2x2 footprints a plane holds side by side
    _, planes = split_ranges("r/v0.zarr", {"z": 10, "y": 600, "x": 700}, footprint(RULE, "zyx"), RULE.split)
    drawn = select_samples(RULE, "r", 0, "zyx", (10, 600, 700), VOX, wanted)[0]
    for split, samples in drawn.items():
        assert len(samples) == wanted[split]
        for sample in samples:
            assert planes[split][0] <= sample["plane"]["z"] < planes[split][1]
            y, x = sample["starts"]["4"]
            assert 0 <= y <= (600 - 256) // 4 and 0 <= x <= (700 - 256) // 4
    assert len({tuple(s["starts"]["4"]) for s in drawn["train"]}) > 4   # positions, not four tiles


def test_a_volume_exactly_one_footprint_wide_holds_one_crop_at_zero():
    drawn = select_samples(RULE, "r", 0, "yx", (256, 256), {"y": 10.0, "x": 10.0}, {"train": 5, "val": 5, "test": 5})[0]
    # the one plane is in one split and has one position: five draws of it are one crop, the other splits get []
    assert sum(len(s) for s in drawn.values()) == 1
    assert all(s["starts"] == {"1": [96, 96], "2": [32, 32], "4": [0, 0]} for split in drawn.values() for s in split)


def test_a_position_drawn_twice_is_one_crop_and_a_larger_count_still_only_adds():
    """A 260x260 plane holds 2x2 positions (starts 0 and 4 on each axis): no list repeats one, however many draws."""
    few = select_samples(RULE, "r", 0, "yx", (260, 260), {"y": 10.0, "x": 10.0}, {"train": 3, "val": 3, "test": 3})[0]
    many = select_samples(RULE, "r", 0, "yx", (260, 260), {"y": 10.0, "x": 10.0}, {"train": 99, "val": 99, "test": 99})[0]
    for split, samples in many.items():
        keys = [tuple(s["starts"]["1"]) for s in samples]
        assert len(keys) == len(set(keys)) and len(keys) in (0, 4)
        assert samples[:len(few[split])] == few[split]


def test_2d_volume_has_no_plane_key():
    drawn = select_samples(RULE, "r", 0, "yx", (600, 700), {"y": 10.0, "x": 10.0}, COUNTS)[0]   # one plane, one split
    assert [s["plane"] for samples in drawn.values() for s in samples[:1]] == [{}]


def test_crops_of_a_split_may_overlap():
    """One plane per split holds 2x2 footprints side by side; 50 crops on it overlap, each finer crop inside its
    coarsest footprint."""
    dense = PlanRule(seed=0, patch=64, levels=(1, 2, 4), samples={"train": 50, "val": 50},
                     split={"policy": "fractions", "fractions": {"train": 0.5, "val": 0.5}, "seed": 0},
                     channel_recipe=None)
    drawn = select_samples(dense, "r", 0, "zyx", (2, 512, 512), VOX, dense.samples)[0]
    for split, samples in drawn.items():
        assert 40 < len(samples) <= 50   # a position drawn twice is listed once
        boxes = [{"raw": 0, "plane": s["plane"], "y": s["starts"]["4"][0] * 4, "x": s["starts"]["4"][1] * 4}
                 for s in samples]
        assert any(overlap_frac(a, b, 256) > 0 for i, a in enumerate(boxes) for b in boxes[i + 1:])
        for s in samples:   # a finer crop lies inside the coarsest footprint
            (y4, x4), (y1, x1) = s["starts"]["4"], s["starts"]["1"]
            assert 4 * y4 <= y1 and y1 + 64 <= 4 * y4 + 256 and 4 * x4 <= x1 and x1 + 64 <= 4 * x4 + 256


def test_another_seed_draws_other_crops():
    drawn = select_samples(RULE, "r", 0, "zyx", (10, 600, 700), VOX, COUNTS)[0]
    other = select_samples(PlanRule(**{**RULE.__dict__, "seed": 1}), "r", 0, "zyx", (10, 600, 700), VOX, COUNTS)[0]
    assert other["train"] != drawn["train"]


def test_stage_plan_boxes_align_and_only_touched_chunks_are_planned():
    samples = {"train": [{"plane": {"z": 2}, "centre_nm": [0, 0], "levels": [1, 2, 4], "patch": 64,
                          "starts": {"1": [100, 200], "2": [50, 100], "4": [25, 50]}}]}
    plan = stage_plan(samples, "zyx", (10, 600, 700), (1, 2, 4), 64)
    l4 = plan.levels[2]
    assert l4.origin == {"z": 2, "y": 100, "x": 200} and l4.origin["y"] % 4 == 0
    assert l4.extent == {"z": 1, "y": 64 * 4, "x": 64 * 4}
    assert l4.shape == (1, 64, 64) and l4.chunks == {(0, 0, 0)}
    l1 = plan.levels[0]
    # a chunk grid aligned to the box origin
    assert l1.origin == {"z": 2, "y": 100, "x": 200} and l1.chunks == {(0, 0, 0)}
    assert planned_bytes(plan, 2, 1) == 3 * 64 * 64 * 2


def test_planned_bytes_count_what_samples_cover_and_never_more_than_the_chunk():
    at = lambda y0, x0: {"plane": {"z": 0}, "centre_nm": [0, 0], "levels": [1], "patch": 64, "starts": {"1": [y0, x0]}}
    # the box starts at (0, 0), so a sample at (10, 20) lies across four chunks and covers 64 x 64 of them
    plan = stage_plan({"train": [at(0, 0), at(10, 20)]}, "zyx", (1, 600, 700), (1,), 64)
    assert len(plan.levels[0].chunks) == 4
    # chunk (0, 0) holds the first sample whole and 54 x 44 of the second: counted to the chunk and no further.
    # The second sample's other three parts are 54 x 20, 10 x 44 and 10 x 20.
    assert planned_bytes(plan, 2, 3) == (64 * 64 + 54 * 20 + 10 * 44 + 10 * 20) * 2 * 3
    apart = stage_plan({"train": [at(0, 0), at(100, 200)]}, "zyx", (1, 600, 700), (1,), 64)
    assert len(apart.levels[0].chunks) == 5 and planned_bytes(apart, 1, 1) == 2 * 64 * 64


def test_unplanned_planes_between_planned_ones_have_no_chunks_and_overlaps_dedupe():
    s = lambda z, y0: {"plane": {"z": z}, "centre_nm": [0, 0], "levels": [1], "patch": 64, "starts": {"1": [y0, 0]}}
    plan = stage_plan({"train": [s(1, 0), s(4, 32), s(4, 40)]}, "zyx", (10, 600, 700), (1,), 64)
    l1 = plan.levels[0]
    assert l1.origin == {"z": 1, "y": 0, "x": 0} and l1.extent["z"] == 4
    # plane 4 is box index 3; y 32..104 touches chunk rows 0 and 1
    assert l1.chunks == {(0, 0, 0), (3, 0, 0), (3, 1, 0)}


def test_stage_plan_spans_only_the_stored_axes():
    samples = {"train": [{"plane": {}, "centre_nm": [0, 0], "levels": [1, 2], "patch": 64,
                          "starts": {"1": [64, 0], "2": [40, 100]}}], "val": []}
    plan = stage_plan(samples, "yx", (600, 700), (1, 2), 64)
    l1, l2 = plan.levels
    assert l1.origin == {"y": 64, "x": 0} and l1.shape == (64, 64) and l1.chunks == {(0, 0)}
    assert l2.origin == {"y": 80, "x": 200} and l2.extent == {"y": 128, "x": 128} and l2.chunks == {(0, 0)}
    with_channels = stage_plan(samples, "cyx", (3, 600, 700), (1, 2), 64).levels[0]
    assert with_channels.shape == (1, 64, 64) and with_channels.chunks == {(0, 0, 0)}
    with pytest.raises(ValueError, match="no samples planned"):
        stage_plan({"train": [], "val": []}, "yx", (600, 700), (1,), 64)


def test_plan_digest_golden():   # mia-workflows pins the same hex from its own plan_digest(rule_dict)
    rule = PlanRule(seed=0, patch=256, levels=(1, 2, 4), samples={"train": 1000, "val": 20, "test": 20},
                    split={"policy": "fractions", "fractions": {"train": 0.8, "val": 0.1, "test": 0.1}, "seed": 0},
                    channel_recipe=None)
    assert rule.digest() == "2827e3d249deb0a8bb8ecc10cb579ce0f37c9a4d2667f04af2914388bc04ae74"


FILTERS = ({"name": "content"}, {"name": "labelled"})


def golden_rule(**more) -> PlanRule:
    return PlanRule(seed=0, patch=256, levels=(1, 2, 4), samples={"train": 1000, "val": 20, "test": 20},
                    split={"policy": "fractions", "fractions": {"train": 0.8, "val": 0.1, "test": 0.1}, "seed": 0},
                    channel_recipe=None, **more)


def test_a_rule_without_filters_documents_none():   # its digest and its recorded parameters hold no filters key
    assert "filters" not in golden_rule().document()
    assert golden_rule().digest() == "2827e3d249deb0a8bb8ecc10cb579ce0f37c9a4d2667f04af2914388bc04ae74"


def test_plan_digest_with_filters_golden():   # mia-workflows pins the same hex from its own plan_digest(rule_dict)
    rule = golden_rule(filters=FILTERS)
    assert rule.document()["filters"] == list(FILTERS)
    assert rule.digest() == "543be40667f56b2ed78ee2da2472d6bf56a12649a3711589d3db493e1d5dbc5d"


def test_load_plan_reads_filters(tmp_path):
    rule = {"seed": 0, "patch": 64, "levels": [1, 2], "samples": {"train": 1}, "split": {}, "channel_recipe": None}
    path = tmp_path / "plan-rule.json"
    path.write_text(json.dumps({"artifact_id": "a", "levels_key": "k", "rule": rule}))
    assert load_plan(path).rule.filters == ()
    path.write_text(json.dumps({"artifact_id": "a", "levels_key": "k", "rule": {**rule, "filters": list(FILTERS)}}))
    assert load_plan(path).rule.filters == FILTERS


def select(counts, keep=None, shape=(40, 2000, 2000), rule=RULE):
    return select_samples(rule, "r", 0, "zyx", shape, VOX, counts, keep)


def test_select_without_keep_stages_every_draw():
    counts = {"train": 10, "val": 3, "test": 3}
    samples, selection = select(counts)
    assert {split: len(drawn) for split, drawn in samples.items()} == counts
    assert selection["train"] == {"wanted": 10, "staged": 10, "draws": 10, "rejected": {}}


def test_keep_rejections_are_redrawn_until_the_count():
    calls = []

    def every_other(sample):
        calls.append(sample)
        return "content" if len(calls) % 2 else None

    samples, selection = select({"train": 10}, every_other)
    assert len(samples["train"]) == 10
    assert selection["train"] == {"wanted": 10, "staged": 10, "draws": 20, "rejected": {"content": 10}}
    assert samples["train"] == calls[1::2]   # the kept ones, in the order they were drawn


def test_the_search_gives_up_after_a_run_of_rejections(monkeypatch):
    monkeypatch.setattr(plan, "GIVE_UP", 7)
    seen = []

    def third_only(sample):
        seen.append(sample)
        return None if len(seen) == 3 else "labelled"

    samples, selection = select({"train": 5}, third_only)
    assert len(samples["train"]) == 1 and len(seen) == 3 + 7   # the run starts again after the kept one
    assert selection["train"] == {"wanted": 5, "staged": 1, "draws": 10, "rejected": {"labelled": 9}}


def test_a_volume_with_one_position_ends(monkeypatch):
    monkeypatch.setattr(plan, "GIVE_UP", 50)
    calls = []
    samples, selection = select({"train": 4}, lambda sample: calls.append(sample), shape=(1, 256, 256),
                                rule=dataclasses.replace(RULE, split={**RULE.split, "fractions": {"train": 1.0}}))
    assert len(samples["train"]) == 1 and len(calls) == 1   # a repeat is rejected unread
    assert selection["train"] == {"wanted": 4, "staged": 1, "draws": 51, "rejected": {"repeat": 50}}


def test_a_larger_count_extends_a_smaller_under_a_keep():
    def keep(sample):   # depends on the sample alone, as a filter does
        return "content" if sample["starts"]["1"][0] % 3 == 0 else None

    few, many = select({"train": 6}, keep)[0]["train"], select({"train": 20}, keep)[0]["train"]
    assert len(few) == 6 and many[:6] == few


def test_a_split_without_room_wants_none():
    samples, selection = select({"train": 4, "val": 4, "test": 4}, lambda sample: None, shape=(1, 300, 300))
    assert sum(len(v) for v in samples.values()) == 4   # under three footprints: the volume is one split's
    assert sorted(split for split, counts in selection.items() if counts["wanted"]) == sorted(
        split for split, kept in samples.items() if kept)


def test_stage_plan_of_deep_samples_scales_z_and_plans_a_chunk_per_plane():
    sample = {"plane": {}, "size": {"z": 4}, "centre_nm": [0, 0, 0], "levels": [1, 2], "patch": 64,
              "starts": {"1": [12, 100, 200], "2": [4, 50, 100]}}
    plan = stage_plan({"train": [sample]}, "czyx", (2, 40, 600, 700), (1, 2), 64)
    assert plan.scaled == "zyx"
    fine, coarse = plan.levels
    assert fine.origin == {"z": 12, "y": 100, "x": 200} and fine.extent == {"z": 4, "y": 64, "x": 64}
    assert fine.shape == (1, 4, 64, 64) and fine.chunks == {(0, z, 0, 0) for z in range(4)}
    assert coarse.origin == {"z": 8, "y": 100, "x": 200} and coarse.extent == {"z": 8, "y": 128, "x": 128}
    assert coarse.shape == (1, 4, 64, 64) and coarse.chunks == {(0, z, 0, 0) for z in range(4)}
    assert stage_plan({"train": [{**sample, "plane": {"z": 3}, "size": {}, "starts": {"1": [100, 200], "2": [50, 100]}}]},
                      "zyx", (40, 600, 700), (1, 2), 64).scaled == "yx"


# ---- a raw the rule gathers: its crops lie on as few planes as hold them (a read of it costs the plane)

ONE_SPLIT = {"policy": "fractions", "fractions": {"train": 1.0}, "seed": 0}


def gathering(levels=(1,), patch=256, split=None, **more) -> PlanRule:
    return PlanRule(seed=0, patch=patch, levels=levels, samples={}, split=split or RULE.split, channel_recipe=None,
                    gather=(0,), **more)


def planes_of(samples: list[dict]) -> list[int]:
    """The z each crop starts at, in the order they were drawn, each once."""
    starts = [sample["plane"]["z"] if "z" in sample["plane"] else sample["starts"]["1"][0] for sample in samples]
    return list(dict.fromkeys(starts))


def test_a_rule_that_gathers_nothing_documents_no_gather_and_keeps_its_digest():
    assert "gather" not in golden_rule().document() and golden_rule(gather=()).digest() == golden_rule().digest()
    assert golden_rule(gather=(0, 2)).document()["gather"] == [0, 2]
    # mia-workflows pins the same hex from its own plan_digest(rule_dict)
    assert golden_rule(gather=(0,)).digest() == "830dd7d1617b56c48cfce4b6a0f64088d75641919256389ca766deaddbd83433"


def test_load_plan_reads_gather(tmp_path):
    rule = {"seed": 0, "patch": 64, "levels": [1, 2], "samples": {"train": 1}, "split": {}, "channel_recipe": None}
    path = tmp_path / "plan-rule.json"
    path.write_text(json.dumps({"artifact_id": "a", "levels_key": "k", "rule": {**rule, "gather": [1]}}))
    assert load_plan(path).rule.gather == (1,)


def test_a_raw_the_rule_does_not_name_is_drawn_as_without_the_rule():
    counts = {"train": 10, "val": 3, "test": 3}
    assert select(counts, rule=dataclasses.replace(RULE, gather=(1,))) == select(counts)


@pytest.mark.parametrize("levels, holds, planes", [((1,), 64, 1), ((1, 2), 16, 4)])
def test_gathered_crops_come_from_as_few_planes_as_hold_them(levels, holds, planes):
    """64 crops of 256 from a stack of 2,048 × 2,048 planes: a plane holds 64 footprints of one level and 16 of two."""
    samples, selection = select({"train": 64}, shape=(100, 2048, 2048), rule=gathering(levels))
    assert len(samples["train"]) == 64 and len(planes_of(samples["train"])) == planes
    assert selection["train"] == {"wanted": 64, "staged": 64, "draws": 64, "rejected": {}, "units": planes}
    places = [tuple(sample["starts"]["1"]) for sample in samples["train"]]
    assert len(set(places)) > 60                                    # placed at random along y and x
    boxes = [(sample["plane"]["z"], *sample["starts"]["1"]) for sample in samples["train"]]
    assert any(a[0] == b[0] and abs(a[1] - b[1]) < 256 and abs(a[2] - b[2]) < 256
               for i, a in enumerate(boxes) for b in boxes[:i])     # and some overlap
    assert any(start % 256 for place in places for start in place)  # on no grid


def test_a_larger_gathered_count_keeps_the_smaller_counts_crops_and_planes():
    few, _ = select({"train": 20}, shape=(100, 2048, 2048), rule=gathering((1, 2)))
    more, _ = select({"train": 64}, shape=(100, 2048, 2048), rule=gathering((1, 2)))
    assert more["train"][:20] == few["train"]
    assert planes_of(more["train"])[:2] == planes_of(few["train"]) and len(planes_of(more["train"])) == 4


def test_splits_cut_along_x_draw_from_the_same_planes():
    """The volume's one order of planes serves every split whose range is not along z."""
    shape = (8, 512, 4096)   # x holds the most footprints, so the volume is cut along x
    assert split_ranges("r/v0.zarr", dict(zip("zyx", shape)), {"z": 1, "y": 64, "x": 64}, RULE.split)[0] == "x"
    samples, _ = select({"train": 40, "val": 16, "test": 8}, shape=shape, rule=gathering(patch=64))
    planes = {split: planes_of(drawn) for split, drawn in samples.items()}
    assert planes["train"][:len(planes["val"])] == planes["val"] and planes["val"][:len(planes["test"])] == planes["test"]
    assert len(planes["test"]) == 1 and len(set(planes["train"])) < 8


def test_a_deep_gathered_crops_run_of_planes_is_one_unit():
    """Crops 4 planes deep at the levels 1 and 2 cover 8 raw planes: a run holds 16 footprints of 512."""
    rule = gathering((1, 2), size={"z": 4}, split=ONE_SPLIT)
    samples, selection = select({"train": 64}, shape=(64, 2048, 2048), rule=rule)
    runs = [sample["starts"]["2"][0] * 2 for sample in samples["train"]]   # where each crop's footprint starts
    assert len(samples["train"]) == 64 and len(set(runs)) == 4 and selection["train"]["units"] == 4
    assert all(runs.count(run) == 16 and run % 2 == 0 and run + 8 <= 64 for run in set(runs))


def test_planes_are_gone_through_again_when_crops_are_still_owed():
    """A plane of 300 × 300 holds one footprint of 256 and 2,025 places for it: owed 64 crops it gives 64."""
    one, selection = select({"train": 64}, shape=(1, 300, 300), rule=gathering(split=ONE_SPLIT))
    assert len({tuple(sample["starts"]["1"]) for sample in one["train"]}) == 64 and selection["train"]["units"] == 1
    stack, _ = select({"train": 64}, shape=(8, 512, 512), rule=gathering(split=ONE_SPLIT))   # a plane holds 4
    planes = [sample["plane"]["z"] for sample in stack["train"]]
    assert sorted(planes.count(z) for z in set(planes)) == [8] * 8
    assert planes[:32] == [z for z in planes_of(stack["train"]) for _ in range(4)]   # 4 from each, then 4 more


def test_under_a_filter_a_plane_that_holds_nothing_is_left_for_the_next():
    rule = gathering((1, 2), split=ONE_SPLIT)   # a plane of 2,048 holds 16 footprints of 512
    first = planes_of(select({"train": 1}, shape=(100, 2048, 2048), rule=rule)[0]["train"])[0]
    samples, selection = select({"train": 20}, lambda sample: "labelled" if sample["plane"]["z"] == first else None,
                                shape=(100, 2048, 2048), rule=rule)
    assert len(samples["train"]) == 20 and first not in planes_of(samples["train"])
    assert selection["train"]["rejected"] == {"labelled": plan.UNIT_GIVE_UP * 16} and selection["train"]["units"] == 2


def test_a_gathered_volume_with_nothing_ends_after_the_run_of_rejections():
    samples, selection = select({"train": 20}, lambda sample: "labelled", shape=(100, 2048, 2048),
                                rule=gathering((1, 2), split=ONE_SPLIT))
    assert samples["train"] == [] and selection["train"]["draws"] == plan.GIVE_UP
    assert selection["train"]["rejected"] == {"labelled": plan.GIVE_UP} and selection["train"]["units"] == 0


def test_gathered_draws_are_the_same_in_two_runs_and_inside_their_split():
    rule = gathering((1, 2), patch=64)
    counts = {"train": 30, "val": 6, "test": 6}
    samples, _ = select(counts, shape=(40, 600, 700), rule=rule)
    assert select(counts, shape=(40, 600, 700), rule=rule)[0] == samples
    cut, ranges = split_ranges("r/v0.zarr", {"z": 40, "y": 600, "x": 700}, footprint(rule, "zyx"), rule.split)
    assert cut == "z" and all(ranges[split][0] <= sample["plane"]["z"] < ranges[split][1]
                              for split, drawn in samples.items() for sample in drawn)
