"""The guard of STAGE_VERSION: what `stage` writes for fixed inputs, as one digest. A staged volume is identified
by the staging version, not by this code's commit, so output that changes under one version would mix volumes
written differently under one id."""
import dataclasses
import hashlib
import json
from pathlib import Path

import numpy as np
import yaml
import zarr
from rangeserver import server  # noqa: F401  (fixture)
from test_smoke import SNAP
from test_stage import VOXEL, io, plan_input, served  # noqa: F401  (io: fixture)

from mia_harness.stage import STAGE_VERSION, stage

# (the staging version, the digest of what it writes): change both together, and only when the output changed
STAGED = ("4", "b3ee7d6c7daf094fb08491804cc843ee49f43d2aa0011d1d6bf6e6a7cb30e3fa")
# what the same version writes for a series, an array with a time axis: pinned beside it, changed with it
SERIES = "973d9088daaf2516dd33b8211faeb918b167251e502dd12e555890129150d514"
SHAPE = (5, 600, 700)
# raw and label data types: the common unsigned ones, a float (its means are exact: quarters), a label type numpy
# names apart from its width, and a raw with no labels
CASES = (("uint16", "uint16"), ("float32", "longlong"), ("uint8", None))


def write_case(directory: Path, raw: str, label: str | None) -> tuple[Path, Path]:
    """A binding and a record over .npy arrays of these data types, with fixed values."""
    directory.mkdir()
    count = int(np.prod(SHAPE))

    def entry(name: str, values: np.ndarray) -> dict:
        np.save(directory / f"{name}.npy", values.reshape(SHAPE))
        return {"snippet": "npy-local", "urls": [], "params": {"path": str(directory / f"{name}.npy")}}

    image = (np.arange(count) % 251 * (0.25 if raw == "float32" else 1)).astype(raw)
    labels = []
    if label:
        ids = (np.arange(count) // 9000 % 7).astype(label)  # bands of seven ids, zero among them
        labels = [{**entry("label", ids), "pairs_with": 0, "label_key": "gt", "segmentation_type": "instance"}]
    binding = directory / "binding.yaml"
    binding.write_text(yaml.safe_dump({"record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40,
                                       "raw": [entry("raw", image)], "labels": labels, "reasons": []}))
    record = directory / "record.yaml"
    arrays = [{"role": "raw", "axes": "zyx", "shape": list(SHAPE), "dtype": raw}]
    record.write_text(yaml.safe_dump({"technical": {"arrays": arrays + ([{"role": "label", "dtype": label}] * bool(label))}}))
    return binding, record


def staged_digest(out: Path) -> list:
    """Every array under `out` (path, shape, data type, chunks, shards, its decoded values) and every group's levels and
    geometry. Left out: what says who wrote it and when, and the bytes of a codec, which a library may change."""
    found = []
    for meta in sorted(out.rglob("zarr.json")):
        node, path = zarr.open(meta.parent, mode="r"), meta.parent.relative_to(out).as_posix()
        if isinstance(node, zarr.Array):
            values = hashlib.sha256(np.ascontiguousarray(node[...]).tobytes()).hexdigest()
            found.append([path, list(node.shape), str(node.dtype), list(node.chunks), list(node.shards), values])
            continue
        attributes = node.attrs.asdict()
        scales = [{**scale, "metadata": {key: value for key, value in (scale.get("metadata") or {}).items()
                                         if key != "commit"}}
                  for scale in (attributes.get("ome") or {}).get("multiscales", [])]
        mia = {key: (attributes.get("mia") or {}).get(key) for key in ("schema", "segmentation_type", "geometry", "plan")}
        found.append([path, scales, mia])
    return found


def test_what_stage_writes_is_what_the_staging_version_names(tmp_path, io, server):  # noqa: F811
    found = []
    for raw, label in CASES:
        binding, record = write_case(tmp_path / f"{raw}-{label}", raw, label)
        served(server, binding)  # a stage records where each array came from
        out = tmp_path / f"out-{raw}-{label}"
        report = stage(binding, SNAP, record, io, plan=plan_input((1, 2, 4), 64, {"train": 4, "val": 1, "test": 1}),
                       voxel=VOXEL, out=out)
        assert report["ok"], report["errors"]
        found.append(staged_digest(out))
    # a rule with a size along z, over the first case's arrays: levels along z, a chunk per plane
    deep = plan_input((1, 2), 64, {"train": 4, "val": 1, "test": 1})
    deep = dataclasses.replace(deep, rule=dataclasses.replace(deep.rule, size={"z": 2}))
    binding = tmp_path / f"{CASES[0][0]}-{CASES[0][1]}" / "binding.yaml"
    report = stage(binding, SNAP, binding.with_name("record.yaml"), io, plan=deep, voxel=VOXEL, out=tmp_path / "out-deep")
    assert report["ok"], report["errors"]
    found.append(staged_digest(tmp_path / "out-deep"))
    # a rule that gathers the raw's crops on planes chosen at random, over the same arrays
    gathered = plan_input((1, 2), 64, {"train": 12, "val": 2, "test": 2})
    gathered = dataclasses.replace(gathered, rule=dataclasses.replace(gathered.rule, gather=(0,)))
    report = stage(binding, SNAP, binding.with_name("record.yaml"), io, plan=gathered, voxel=VOXEL,
                   out=tmp_path / "out-gathered")
    assert report["ok"], report["errors"]
    found.append(staged_digest(tmp_path / "out-gathered"))
    digest = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()
    assert (STAGE_VERSION, digest) == STAGED, (
        "what `harness stage` writes changed, or STAGE_VERSION did. If the output changed, every staged volume "
        "has to be staged again: give src/mia_harness/STAGE_VERSION a new value and record it here with the new "
        f"digest {digest}. If it should not have changed, the change is a defect.")


# What a stage holds under a rule that asks for the source's levels, of a reader that offers a scale. The staging
# version names it as it names every output; the rule's own digest keeps its artifacts apart from the others'.
SCALED = "84eba29de436d8cd9e7d33745e0c3d8bc512af6b9413ffe941ab45019d14b893"


def test_what_a_level_read_from_a_scale_holds(tmp_path, io, server):  # noqa: F811
    binding, record = write_case(tmp_path / "case", *CASES[0])
    document = yaml.safe_load(binding.read_text())
    for entry, kind in ((document["raw"][0], "raw"), (document["labels"][0], "label")):
        fine = np.load(entry["params"]["path"])
        halved = fine[:, ::2, ::2]      # the nearest sample for a label, the rounded block mean for a raw
        if kind == "raw":
            halved = np.rint(fine.reshape(SHAPE[0], SHAPE[1] // 2, 2, SHAPE[2] // 2, 2).mean(axis=(2, 4))).astype(fine.dtype)
        path = Path(entry["params"]["path"]).with_name(f"{kind}-half.npy")
        np.save(path, halved)
        entry["params"]["scales"] = [{"factors": {"y": 2, "x": 2}, "params": {"path": str(path)}}]
    binding.write_text(yaml.safe_dump(document))
    served(server, binding)
    out = tmp_path / "out"
    asked = plan_input((1, 2, 4), 64, {"train": 4, "val": 1, "test": 1})
    asked = dataclasses.replace(asked, rule=dataclasses.replace(asked.rule, use_source_multiscales=True))
    report = stage(binding, SNAP, record, io, plan=asked, voxel=VOXEL, out=out)
    assert report["ok"] and "scales_dropped" not in report, report
    read = {}       # per group and level: the factors of the scale it is (not the scale's file)
    for group in ("raw", "labels/gt"):
        scales = zarr.open_group(out / "v0.zarr" / group, mode="r").attrs["mia"]["source_scales"]
        read[group] = {level: entry["factors"] for level, entry in scales.items()}
    digest = hashlib.sha256(json.dumps([staged_digest(out), read], sort_keys=True).encode()).hexdigest()
    assert digest == SCALED, (
        "what `harness stage` writes under a rule with `use_source_multiscales` changed. Such a volume is identified "
        f"like any other: if this output should change, STAGE_VERSION changes with it (digest {digest}).")


def test_what_stage_writes_for_a_series_is_what_the_staging_version_names(tmp_path, io, server):  # noqa: F811
    """A series is a binding of its own, so it needs no staging version; what is written for one is pinned all the
    same: crops of one frame, crops of several frames, and a movie whose frames are gathered."""
    found = []
    cases = (("tzyx", (9, 8, 150, 140), {"z": 2}, {}), ("tzyx", (9, 8, 150, 140), {"t": 3, "z": 2}, {}),
             ("tyx", (70, 150, 140), {}, {"gather": (0,)}), ("tzyx", (9, 8, 150, 140), {"z": 2}, {"gather_frames": (0,)}))
    for number, (axes, shape, size, more) in enumerate(cases):
        directory = tmp_path / f"case-{number}"
        directory.mkdir()
        count = int(np.prod(shape))
        entries = {}
        for name, values in (("raw", np.arange(count) % 251), ("label", np.arange(count) // 900 % 7)):
            np.save(directory / f"{name}.npy", values.astype("uint16").reshape(shape))
            server.files[f"/{number}-{name}.npy"] = (directory / f"{name}.npy").read_bytes()   # a url of its own
            entries[name] = {"snippet": "npy-local", "urls": [server.url(f"/{number}-{name}.npy")],
                             "params": {"axes": axes}}
        binding, record = directory / "binding.yaml", directory / "record.yaml"
        binding.write_text(yaml.safe_dump({
            "record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40, "raw": [entries["raw"]],
            "labels": [{**entries["label"], "pairs_with": 0, "label_key": "gt", "segmentation_type": "instance"}],
            "reasons": []}))
        record.write_text(yaml.safe_dump({"technical": {"arrays": [{"role": "raw", "dtype": "uint16"},
                                                                   {"role": "label", "dtype": "uint16"}]}}))
        plan = plan_input((1, 2), 16, {"train": 6, "val": 2, "test": 2})
        plan = dataclasses.replace(plan, rule=dataclasses.replace(plan.rule, size=size, **more))
        report = stage(binding, SNAP, record, io, plan=plan, voxel=VOXEL, out=directory / "out")
        assert report["ok"], report["errors"]
        found.append(staged_digest(directory / "out"))
    digest = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()
    assert digest == SERIES, (
        "what `harness stage` writes for a series changed. If that is meant, every staged series has to be staged "
        f"again: give src/mia_harness/STAGE_VERSION a new value and record the new digest {digest} here.")
