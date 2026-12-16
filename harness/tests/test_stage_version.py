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
