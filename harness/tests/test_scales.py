"""A source's own scales: under a rule that asks for the source's levels a level of a stage is the scale the
reader offers at exactly its factors, a scale that is not what it declares is dropped, and no scale is reduced
further; under any other rule, and for a reader that offers nothing, every level is reduced from the array."""
import dataclasses
import json
from pathlib import Path

import numpy as np
import yaml
import zarr
from rangeserver import server  # noqa: F401  (fixture)
from test_smoke import SNAP
from test_stage import VOXEL, io, plan_input, served  # noqa: F401  (io: fixture)

from mia_harness.check import check_stage
from mia_harness.describe import describe_arrays
from mia_harness.pyramid import block_mean, open_pyramid
from mia_harness.run import crop, smoke

SHAPE = (5, 600, 700)
COUNTS = {"train": 4, "val": 1, "test": 1}
MARK = 1    # added to every voxel of a scale, so a level read from it is told from one the harness reduced


def reduced(fine: np.ndarray, z: int, yx: int, kind: str = "raw") -> np.ndarray:
    """`fine` (z, y, x) as a source would store it `z` × `yx` × `yx` coarser: block means (rounded) for a raw, the
    nearest sample for a label; an edge that holds no whole block keeps what it has."""
    pad = [(0, -n % step) for n, step in zip(fine.shape, (z, yx, yx))]
    whole = np.pad(fine, pad, mode="edge")
    if kind == "label":
        return whole[(z - 1) // 2::z, (yx - 1) // 2::yx, (yx - 1) // 2::yx]
    shape = [n for extent, step in zip(whole.shape, (z, yx, yx)) for n in (extent // step, step)]
    return np.rint(whole.reshape(shape).mean(axis=(1, 3, 5))).astype(fine.dtype)


def write_scaled(directory: Path, shape: tuple[int, ...], offered: list[tuple[int, int]], *, label: bool = False,
                 make=reduced, mark: int = MARK) -> tuple[Path, Path, dict[str, np.ndarray]]:
    """A binding and a record over a noise raw (and a label of id blocks) whose reader offers a scale per
    (z factor, y and x factor) of `offered`, made by `make` and marked. Also the arrays by name: `raw`, `label`
    and each scale as `raw-<z>-<yx>`."""
    directory.mkdir(exist_ok=True)
    rng = np.random.default_rng(0)
    z, y, x = np.indices(shape)
    arrays = {"raw": rng.integers(0, 60000, shape).astype(np.uint16)}
    if label:
        arrays["label"] = (z // 3 * 100 + y // 8 * 10 + x // 8).astype(np.uint32)

    def entry(name: str, kind: str) -> dict:
        scales = []
        for sz, syx in offered:
            scale = f"{name}-{sz}-{syx}"
            arrays[scale] = make(arrays[name], sz, syx, kind) + (mark if kind == "raw" else 0)
            arrays[scale] = arrays[scale].astype(arrays[name].dtype)
            np.save(directory / f"{scale}.npy", arrays[scale])
            factors = {axis: n for axis, n in (("z", sz), ("y", syx), ("x", syx)) if n > 1}
            scales.append({"factors": factors, "params": {"path": str(directory / f"{scale}.npy")}})
        np.save(directory / f"{name}.npy", arrays[name])
        return {"snippet": "npy-local", "urls": [], "params": {"path": str(directory / f"{name}.npy"), "scales": scales}}

    labels = [{**entry("label", "label"), "pairs_with": 0, "label_key": "gt", "segmentation_type": "instance"}] if label else []
    binding = directory / "binding.yaml"
    binding.write_text(yaml.safe_dump({"record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40,
                                       "raw": [entry("raw", "raw")], "labels": labels, "reasons": []}))
    record = directory / "record.yaml"
    record.write_text(yaml.safe_dump({"technical": {"arrays": [
        {"role": "raw", "axes": "zyx", "shape": list(shape), "dtype": "uint16"}, {"role": "label", "dtype": "uint32"}]}}))
    return binding, record, arrays


def staged_levels(out: Path, report: dict, group: str = "raw"):
    """Every planned sample with what the staged group holds of it per level: (sample, {factor: array})."""
    pyramid = open_pyramid(out / "v0.zarr" / group)
    for sample in (sample for split in report["volumes"][0]["samples"].values() for sample in split):
        yield sample, {info.factor: np.asarray(pyramid.read(level, pyramid.locate(level, sample)))
                       for level, info in enumerate(pyramid.levels)}


def test_a_level_is_the_scale_of_its_factors_and_no_scale_is_reduced_further(tmp_path, io, server):  # noqa: F811
    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2)], label=True)
    served(server, binding)
    out = tmp_path / "out"
    report = stage(binding, record, io, out, (1, 2, 4))
    assert report["ok"], report["errors"]
    assert "scales_dropped" not in report and check_stage(out)["ok"]
    for sample, levels in staged_levels(out, report):
        plane, starts = sample["plane"]["z"], sample["starts"]
        (y1, x1), (y2, x2), (y4, x4) = starts["1"], starts["2"], starts["4"]
        assert np.array_equal(levels[1], arrays["raw"][plane, y1:y1 + 64, x1:x1 + 64])
        assert np.array_equal(levels[2], arrays["raw-1-2"][plane, y2:y2 + 64, x2:x2 + 64])   # the scale's own voxels
        quartered = block_mean(arrays["raw"][plane, 4 * y4:4 * (y4 + 64), 4 * x4:4 * (x4 + 64)], 4)
        assert np.array_equal(levels[4], quartered)             # no scale of 4: the array reduced in one step
    for sample, levels in staged_levels(out, report, "labels/gt"):
        plane, (y2, x2) = sample["plane"]["z"], sample["starts"]["2"]
        assert np.array_equal(levels[2], arrays["label-1-2"][plane, y2:y2 + 64, x2:x2 + 64])
    # provenance says which level is a scale of the source
    scale = {"factors": {"z": 1, "y": 2, "x": 2}, "params": {"path": str(tmp_path / "raw-1-2.npy")}}
    attributes = zarr.open_group(out / "v0.zarr" / "raw", mode="r").attrs.asdict()
    assert attributes["mia"]["source_scales"] == {"s1": scale}
    assert attributes["ome"]["multiscales"][0]["metadata"]["levels"] == {"s0": "mean", "s1": "source", "s2": "mean"}
    assert [level.get("read_from") for level in report["volumes"][0]["levels"]] == [None, scale, None]


def stage(binding: Path, record: Path, io, out: Path, levels=(1, 2, 4), size: dict | None = None, patch: int = 64,  # noqa: F811
          counts: dict = COUNTS, use_source_multiscales: bool = True) -> dict:
    from mia_harness.stage import stage as run
    plan = plan_input(levels, patch, counts)
    rule = dataclasses.replace(plan.rule, size=size or {}, use_source_multiscales=use_source_multiscales)
    plan = dataclasses.replace(plan, rule=rule)
    return run(binding, SNAP, record, io, plan=plan, voxel=VOXEL, out=out)


def test_a_rule_that_does_not_ask_reads_no_scale(tmp_path, io, server):  # noqa: F811
    def shifted(fine, z, yx, kind):
        return np.roll(reduced(fine, z, yx, kind), 1, axis=2)   # a scale a check would drop

    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2)], make=shifted)
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out", use_source_multiscales=False)
    assert report["ok"] and "scales_dropped" not in report, report      # not opened, so not checked
    attributes = zarr.open_group(tmp_path / "out" / "v0.zarr" / "raw", mode="r").attrs.asdict()
    assert "source_scales" not in attributes["mia"] and "levels" not in attributes["ome"]["multiscales"][0]["metadata"]
    for sample, levels in staged_levels(tmp_path / "out", report):
        plane, (y, x) = sample["plane"]["z"], sample["starts"]["2"]
        assert np.array_equal(levels[2], block_mean(arrays["raw"][plane, 2 * y:2 * (y + 64), 2 * x:2 * (x + 64)], 2))


def test_a_reader_that_offers_nothing_is_staged_as_before(tmp_path, io, server):  # noqa: F811
    binding, record, arrays = write_scaled(tmp_path, SHAPE, [])
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out")
    assert report["ok"], report["errors"]
    attributes = zarr.open_group(tmp_path / "out" / "v0.zarr" / "raw", mode="r").attrs.asdict()
    assert "source_scales" not in attributes["mia"] and "levels" not in attributes["ome"]["multiscales"][0]["metadata"]
    assert all("read_from" not in level for level in report["volumes"][0]["levels"])
    for sample, levels in staged_levels(tmp_path / "out", report):
        plane, (y, x) = sample["plane"]["z"], sample["starts"]["2"]
        assert np.array_equal(levels[2], block_mean(arrays["raw"][plane, 2 * y:2 * (y + 64), 2 * x:2 * (x + 64)], 2))


def test_a_scale_shifted_by_a_voxel_is_dropped_and_its_levels_are_read_from_the_array(tmp_path, io, server):  # noqa: F811
    def shifted(fine, z, yx, kind):
        return np.roll(reduced(fine, z, yx, kind), 1, axis=2)   # the same shape, every voxel one to the right

    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2)], make=shifted)
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out")
    assert report["ok"], report["errors"]
    assert len(report["scales_dropped"]) == 1
    assert "raw 0: scale z 1, y 2, x 2" in report["scales_dropped"][0]
    assert "at sample 0 it matches the array better +1 voxel along x" in report["scales_dropped"][0]
    for sample, levels in staged_levels(tmp_path / "out", report):
        plane, (y, x) = sample["plane"]["z"], sample["starts"]["2"]
        assert np.array_equal(levels[2], block_mean(arrays["raw"][plane, 2 * y:2 * (y + 64), 2 * x:2 * (x + 64)], 2))
    assert "source_scales" not in zarr.open_group(tmp_path / "out" / "v0.zarr" / "raw", mode="r").attrs["mia"]


def test_a_scale_that_is_no_block_mean_is_still_best_where_it_declares(tmp_path, io, server):  # noqa: F811
    def nearest(fine, z, yx, kind):
        return reduced(fine, z, yx, "label")    # one voxel of each block, as a source that strides stores it

    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2)], make=nearest, mark=0)
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out")
    assert report["ok"] and "scales_dropped" not in report, report
    for sample, levels in staged_levels(tmp_path / "out", report):
        plane, (y, x) = sample["plane"]["z"], sample["starts"]["2"]
        assert np.array_equal(levels[2], arrays["raw-1-2"][plane, y:y + 64, x:x + 64])   # the source's downsampling


def test_a_label_scale_of_another_voxel_of_each_block_is_kept(tmp_path, io, server):  # noqa: F811
    def last(fine, z, yx, kind):
        if kind == "raw":
            return reduced(fine, z, yx, kind)
        pad = [(0, -n % step) for n, step in zip(fine.shape, (z, yx, yx))]
        return np.pad(fine, pad, mode="edge")[z - 1::z, yx - 1::yx, yx - 1::yx]   # the last voxel of each block

    binding, record, arrays = write_scaled(tmp_path, (63, 301, 299), [(4, 4)], label=True, make=last)
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out", (1, 4), size={"z": 4}, patch=64,
                   counts={"train": 4, "val": 2, "test": 2})
    assert report["ok"] and "scales_dropped" not in report, report
    for sample, levels in staged_levels(tmp_path / "out", report, "labels/gt"):
        z, y, x = sample["starts"]["4"]
        assert np.array_equal(levels[4].reshape(4, 64, 64), arrays["label-4-4"][z:z + 4, y:y + 64, x:x + 64])


def test_a_scale_a_crop_holds_too_few_voxels_of_is_not_used(tmp_path, io, server):  # noqa: F811
    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2), (1, 4)])
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out", patch=32)   # 16 voxels of the first scale, 8 of the second
    assert report["ok"], report["errors"]
    assert len(report["scales_dropped"]) == 1 and report["scales_dropped"][0].startswith(
        "raw 0: not checked and not used, sample 0 holds fewer than 16 voxels of each along y or x: "
        "scale z 1, y 4, x 4 (")
    levels = report["volumes"][0]["levels"]
    assert levels[1]["read_from"]["factors"] == {"z": 1, "y": 2, "x": 2}   # the scale that could be checked
    assert "read_from" not in levels[2]                                    # reduced from the array


def test_an_odd_edge_and_scales_along_z_serve_a_deep_crop(tmp_path, io, server):  # noqa: F811
    shape = (63, 301, 299)      # no whole block at any edge: a scale's shape is the array's over its factor, up
    binding, record, arrays = write_scaled(tmp_path, shape, [(1, 2), (2, 2), (4, 4)], label=True)
    served(server, binding)
    out = tmp_path / "out"
    report = stage(binding, record, io, out, size={"z": 4}, patch=64, counts={"train": 4, "val": 2, "test": 2})
    assert report["ok"], report["errors"]
    assert "scales_dropped" not in report and check_stage(out)["ok"]
    factors = {path: entry["factors"] for path, entry in
               zarr.open_group(out / "v0.zarr" / "raw", mode="r").attrs["mia"]["source_scales"].items()}
    assert factors == {"s1": {"z": 2, "y": 2, "x": 2}, "s2": {"z": 4, "y": 4, "x": 4}}   # never the scale that keeps z
    for group, kind in (("raw", "raw"), ("labels/gt", "label")):
        for sample, levels in staged_levels(out, report, group):
            for factor, name in ((2, f"{kind}-2-2"), (4, f"{kind}-4-4")):
                z, y, x = sample["starts"][str(factor)]
                assert np.array_equal(levels[factor].reshape(4, 64, 64), arrays[name][z:z + 4, y:y + 64, x:x + 64])


def test_a_series_takes_a_level_of_each_frame_from_its_scale(tmp_path, io, server):  # noqa: F811
    shape = (3, 16, 150, 150)      # t, z, y, x: no level scales time, and neither does a scale
    fine = np.random.default_rng(1).integers(0, 60000, shape).astype(np.uint16)
    halved = np.stack([reduced(frame, 2, 2) for frame in fine]) + MARK
    for name, values in (("raw", fine), ("raw-half", halved)):
        np.save(tmp_path / f"{name}.npy", values)
    scale = {"factors": {"z": 2, "y": 2, "x": 2}, "params": {"path": str(tmp_path / "raw-half.npy")}}
    binding, record = tmp_path / "binding.yaml", tmp_path / "record.yaml"
    binding.write_text(yaml.safe_dump({
        "record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40, "labels": [], "reasons": [],
        "raw": [{"snippet": "npy-local", "urls": [],
                 "params": {"path": str(tmp_path / "raw.npy"), "axes": "tzyx", "scales": [scale]}}]}))
    record.write_text(yaml.safe_dump({"technical": {"arrays": [{"role": "raw", "dtype": "uint16"}]}}))
    served(server, binding)
    out = tmp_path / "out"
    report = stage(binding, record, io, out, (1, 2), size={"t": 2, "z": 4}, patch=64,
                   counts={"train": 3, "val": 1, "test": 1})
    assert report["ok"], report["errors"]
    assert "scales_dropped" not in report and check_stage(out)["ok"]
    assert report["volumes"][0]["levels"][1]["read_from"]["factors"] == {"z": 2, "y": 2, "x": 2}
    for sample, levels in staged_levels(out, report):
        t, z, y, x = sample["starts"]["2"]
        assert np.array_equal(levels[2].reshape(2, 4, 64, 64), halved[t:t + 2, z:z + 4, y:y + 64, x:x + 64])


def test_a_scale_that_keeps_z_is_no_level_of_a_deep_crop(tmp_path, io, server):  # noqa: F811
    binding, record, arrays = write_scaled(tmp_path, (64, 300, 300), [(1, 2)])   # an anisotropic source
    served(server, binding)
    out = tmp_path / "out"
    report = stage(binding, record, io, out, (1, 2), size={"z": 4}, patch=32, counts={"train": 4, "val": 2, "test": 2})
    assert report["ok"], report["errors"]
    assert "scales_dropped" not in report and check_stage(out)["ok"]
    assert "source_scales" not in zarr.open_group(out / "v0.zarr" / "raw", mode="r").attrs["mia"]
    for sample, levels in staged_levels(out, report):
        z, y, x = sample["starts"]["2"]
        blocks = arrays["raw"][2 * z:2 * (z + 4), 2 * y:2 * (y + 32), 2 * x:2 * (x + 32)].reshape(4, 2, 32, 2, 32, 2)
        assert np.array_equal(levels[2].reshape(4, 32, 32), np.rint(blocks.mean(axis=(1, 3, 5))).astype(np.uint16))


def test_a_scale_that_does_not_open_as_declared_is_dropped_and_the_job_goes_on(tmp_path, io, server):  # noqa: F811
    binding, record, arrays = write_scaled(tmp_path, SHAPE, [(1, 2)])
    document = yaml.safe_load(binding.read_text())
    params = document["raw"][0]["params"]
    good = params["scales"][0]
    params["scales"] = [{"factors": {"y": 4, "x": 4}, "params": good["params"]},      # another shape than declared
                        {"factors": {"y": 2, "x": 3}, "params": good["params"]},      # y and x scaled unequally
                        {"factors": {"c": 2}, "params": good["params"]},              # no spatial axis
                        {"factors": {"y": 2, "x": 2}, "params": {"key": "s1"}},       # a param the snippet has not
                        "s1", good]
    binding.write_text(yaml.safe_dump(document))
    served(server, binding)
    report = stage(binding, record, io, tmp_path / "out")
    assert report["ok"], report["errors"]
    assert len(report["scales_dropped"]) == 5 and all(line.startswith("raw 0: scale ") for line in report["scales_dropped"])
    assert "opens as zyx [5, 300, 350] uint16, where its factors on zyx [5, 600, 700] give [5, 150, 175] uint16" in (
        report["scales_dropped"][0])
    assert report["volumes"][0]["levels"][1]["read_from"]["factors"] == {"z": 1, "y": 2, "x": 2}   # the good one


def test_fewer_bytes_are_fetched_with_the_sources_scales(tmp_path, server, monkeypatch):  # noqa: F811
    from mia_harness import io as io_module
    from mia_harness.cache import DatasetCache
    from mia_harness.io import IO

    monkeypatch.setattr(io_module, "BLOCK", 1 << 14)   # blocks well under a plane of the test arrays
    fetched = {}
    for name, offered in (("with", [(2, 2), (4, 4)]), ("without", [])):
        directory = tmp_path / name
        binding, record, arrays = write_scaled(directory, (64, 300, 300), offered)
        document = yaml.safe_load(binding.read_text())
        entry = document["raw"][0]
        for scale in entry["params"]["scales"]:   # each scale by range from its own url, a plane a request
            path = Path(scale["params"].pop("path"))
            server.files[f"/{name}/{path.name}"] = path.read_bytes()
            scale["params"]["url"] = server.url(f"/{name}/{path.name}")
        server.files[f"/{name}/raw.npy"] = Path(entry["params"].pop("path")).read_bytes()
        entry["urls"], entry["params"]["lazy"] = [server.url(f"/{name}/raw.npy")], True
        binding.write_text(yaml.safe_dump(document))
        job = IO(DatasetCache(directory / "shared", directory / "private", True), directory / "staging", 1 << 30,
                 {"127.0.0.1"})
        report = stage(binding, record, job, directory / "out", size={"z": 4}, patch=64,
                       counts={"train": 2, "val": 1, "test": 1})
        job.close()
        assert report["ok"] and "scales_dropped" not in report, report
        fetched[name] = report["bytes_fetched"]
    # this reader fetches a whole plane for any box of it, so only the planes saved along z show here
    assert fetched["with"] < 0.6 * fetched["without"]


class Before:
    """The job's io as a harness pinned before `read_many` hands it to a reader: everything but that method."""

    def __init__(self, io):  # noqa: F811
        self._io = io

    def __getattr__(self, name: str):
        if name == "read_many":
            raise AttributeError(name)
        return getattr(self._io, name)


def test_a_reader_that_reads_many_at_once_reads_one_at_a_time_on_a_harness_without(tmp_path, io, server):  # noqa: F811
    from mia_harness.api import Source
    from mia_harness.loader import load_snippet

    data = np.arange(6 * 40 * 50, dtype=np.uint16).reshape(6, 40, 50)
    np.save(tmp_path / "raw.npy", data)
    server.files["/raw.npy"] = (tmp_path / "raw.npy").read_bytes()
    source = Source((server.url("/raw.npy"),), {"lazy": True})
    reader = load_snippet(SNAP, "npy-local", set(), source.params)
    box = {"z": slice(1, 5), "y": slice(3, 30), "x": slice(10, 20)}
    with_many = reader.open_array(source, io).read(box)
    assert not hasattr(Before(io), "read_many") and hasattr(io, "read_many")
    without = reader.open_array(source, Before(io)).read(box)
    assert np.array_equal(with_many, data[1:5, 3:30, 10:20]) and np.array_equal(without, with_many)


def test_smoke_and_crop_say_which_scale_is_not_what_it_declares(tmp_path, io):  # noqa: F811
    def shifted(fine, z, yx, kind):
        return np.roll(reduced(fine, z, yx, kind), 1, axis=1) if yx == 4 else reduced(fine, z, yx, kind)

    binding, record, _ = write_scaled(tmp_path, (6, 600, 700), [(1, 2), (2, 2), (1, 4)], make=shifted)
    out = smoke(binding, SNAP, record, io)
    assert out["ok"]
    dropped = [line for line in out["warnings"] if "dropped" in line]
    assert dropped == ["raw 0: scale z 1, y 4, x 4 ({'path': '%s'}) dropped: at the patch at the origin of plane 0 it "
                       "matches the array better +1 voxel along y than at the index it declares" % (tmp_path / "raw-1-4.npy")]
    report = crop(binding, SNAP, record, io, n=4, seed="s", round_id="i1-e2", batch=0, out=tmp_path / "crops")
    assert report["made"] == 4 and not report["errors"]
    assert [line for line in report["warnings"] if "dropped" in line and "crop i1-e2-b0-000" in line]
    assert report["source_scales"] == {"0": [{"z": 1, "y": 2, "x": 2}, {"z": 2, "y": 2, "x": 2}]}
    assert json.loads((tmp_path / "crops" / "report.json").read_text())["source_scales"] == report["source_scales"]


def test_crop_reports_the_scales_that_hold_for_a_raw_and_its_labels(tmp_path, io):  # noqa: F811
    def raw_only(fine, z, yx, kind):
        shifted = kind == "label" and yx == 4      # the label's second scale is one voxel off, the raw's is right
        return np.roll(reduced(fine, z, yx, kind), 1, axis=2) if shifted else reduced(fine, z, yx, kind)

    binding, record, _ = write_scaled(tmp_path, (6, 600, 700), [(1, 2), (1, 4)], label=True, make=raw_only)
    report = crop(binding, SNAP, record, io, n=2, seed="s", round_id="i1-e3", batch=0, out=tmp_path / "crops")
    assert report["made"] == 2 and not report["errors"]
    assert [line for line in report["warnings"] if line.startswith("label gt: scale z 1, y 4, x 4")]
    assert report["source_scales"] == {"0": [{"z": 1, "y": 2, "x": 2}]}


def test_describe_reports_the_scales_an_array_offers(tmp_path, io):  # noqa: F811
    binding, record, _ = write_scaled(tmp_path, SHAPE, [(1, 2)])
    described = describe_arrays(binding, SNAP, record, io)
    assert described["raw"][0]["scales"] == [{"factors": {"y": 2, "x": 2}, "params": {"path": str(tmp_path / "raw-1-2.npy")}}]
    plain, record, _ = write_scaled(tmp_path / "plain", SHAPE, [])
    assert "scales" not in describe_arrays(plain, SNAP, record, io)["raw"][0]


def test_the_worker_finds_this_module_by_its_name():
    import mia_harness.scales
    assert Path(mia_harness.scales.__file__).name == "scales.py"   # mia_buffers.jobspec asks a pinned harness for it
