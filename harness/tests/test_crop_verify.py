"""harness crop, verify and preview end to end on npy-local, served over HTTP so io records validators."""
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml
from rangeserver import RangeServer

from mia_harness import cli, pyramid, run
from mia_harness.png import read_png, write_png

SNAP = Path(__file__).parent
IDS = [f"i12-e99-b1-{i:03d}" for i in range(4)]


def env(mp, cap=1 << 30):
    mp.setenv("MIA_HARNESS_JOB_BYTES", str(cap))
    mp.setenv("MIA_HARNESS_ALLOWED_HOSTS", "127.0.0.1")
    mp.setenv("MIA_HARNESS_COMMIT", "c" * 40)
    mp.setenv("MIA_HARNESS_ENV_DIGEST", "d" * 64)


def save(tmp, name, a):
    p = tmp / f"{name}.npy"
    np.save(p, a)
    return p.read_bytes()


@pytest.fixture(scope="module")
def ds(tmp_path_factory):
    """(tmp, binding, record): a 2x600x600 uint16 raw and an instance label of 40 px squares, over HTTP."""
    tmp = tmp_path_factory.mktemp("ds")
    yy, xx = np.mgrid[:600, :600]
    with RangeServer() as srv:
        srv.files["/raw.npy"] = save(tmp, "raw", np.random.default_rng(0).integers(0, 4000, (2, 600, 600), np.uint16))
        srv.files["/gt.npy"] = save(tmp, "gt", np.stack([(yy // 40) * 16 + xx // 40] * 2).astype(np.uint16))
        b, r = tmp / "binding.yaml", tmp / "record.yaml"
        b.write_text(yaml.safe_dump({
            "record": "r", "record_commit": "0" * 40, "snippets_commit": "1" * 40,
            "raw": [{"snippet": "npy-local", "urls": [srv.url("/raw.npy")], "params": {}}],
            "labels": [{"snippet": "npy-local", "urls": [srv.url("/gt.npy")], "params": {}, "pairs_with": 0,
                        "label_key": "gt", "segmentation_type": "instance"}],
            "reasons": []}))
        r.write_text(yaml.safe_dump({"license": {"spdx": "CC-BY-4.0"}}))
        yield tmp, b, r


def crop(ds, name, n=16, *extra):
    tmp, b, r = ds
    out = tmp / name
    code = cli.main(["crop", str(b), "--snippets", str(SNAP), "--record", str(r), "--n", str(n), "--seed", "s1",
                     "--round", "i12-e99", "--batch", "1", "--out", str(out), "--work", str(tmp / f"work-{name}"),
                     *extra])
    return code, out, json.loads((out / "report.json").read_text())


@pytest.fixture(scope="module")
def made(ds):
    with pytest.MonkeyPatch.context() as mp:
        env(mp)
        return crop(ds, "out")


def verify(ds, d, existing=None):
    out = d.parent / f"{d.name}-verify.json"
    args = ["verify", str(d), "--binding", str(ds[1]), "--out", str(out)]
    if existing:
        args += ["--existing", str(existing)]
    return cli.main(args), json.loads(out.read_text())


def meta(d, cid):
    return json.loads((d / cid / "crop.json").read_text())


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def manifest(tmp, *entries):
    p = tmp / "manifest.json"
    p.write_text(json.dumps({"crops": list(entries), "count": len(entries)}))
    return p


def test_crop_makes_half_the_capacity_with_full_provenance(made):
    code, out, rep = made
    assert code == 0
    assert {k: rep[k] for k in ("requested_n", "n", "capacity", "made", "errors")} == \
        {"requested_n": 16, "n": 4, "capacity": 8, "made": 4, "errors": []}
    assert rep["source_shapes"] == {"0": {"axes": "zyx", "shape": [2, 600, 600]}} and rep["source_access"] == {"0": "chunk"}
    assert sorted(p.name for p in out.iterdir() if p.is_dir()) == IDS
    m = meta(out, IDS[0])
    assert m["licence"] == "CC-BY-4.0" and m["crop_id"] == IDS[0] and m["round_id"] == "i12-e99"
    assert m["harness"] == {"commit": "c" * 40, "env_digest": "d" * 64}
    assert m["snippets"] == [{"name": "npy-local", "commit": "1" * 40}] * 2
    assert set(m["source"]["validators"]) == set(m["source"]["urls"]) and m["source"]["raw_index"] == 0
    assert m["box"]["h"] == m["box"]["w"] == 256 and m["plane"]["c"] is None and m["plane"]["z"] in (0, 1)
    assert m["mapping"]["kind"] == "stretch" and m["source_dtype"] == "uint16" and m["extent_um"] is None
    assert m["labels"] == [{"label_key": "gt", "segmentation_type": "instance", "mapping": {"kind": "identity"}}]
    assert m["source_shape"] == {"axes": "zyx", "shape": [2, 600, 600]} and m["bytes_fetched"] > 0


def test_same_seed_gives_byte_identical_pngs(ds, made, monkeypatch):
    env(monkeypatch)
    _, again, _ = crop(ds, "again")
    pngs = sorted(p.relative_to(made[1]) for p in made[1].rglob("*.png"))
    assert len(pngs) == 8 and pngs == sorted(p.relative_to(again) for p in again.rglob("*.png"))
    assert all((made[1] / p).read_bytes() == (again / p).read_bytes() for p in pngs)


def test_verify_passes_and_lists_checksums(ds, made):
    code, res = verify(ds, made[1])
    assert code == 0 and res["ok_count"] == res["n"] == 4 and res["errors"] == []
    c = res["crops"][0]
    assert c["errors"] == [] and set(c["files"]) == {"crop.json", "raw.png", "labels/gt.png"}
    assert c["files"]["raw.png"] == sha(made[1] / IDS[0] / "raw.png")


def test_tampered_png_fails_that_crop(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    p = d / IDS[1] / "raw.png"
    b = bytearray(p.read_bytes())
    b[len(b) // 2] ^= 0xFF
    p.write_bytes(bytes(b))
    code, res = verify(ds, d)
    assert code == 1 and res["ok_count"] == 3 and [c["ok"] for c in res["crops"]] == [True, False, True, True]


def test_labels_missing_against_the_binding_fail_that_crop(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    m = meta(d, IDS[1])
    (d / IDS[1] / "crop.json").write_text(json.dumps({**m, "labels": []}))   # crop job "forgot" gt
    (d / IDS[2] / "labels" / "gt.png").unlink()
    code, res = verify(ds, d)
    assert code == 1 and [c["ok"] for c in res["crops"]] == [True, False, False, True]
    assert "not the binding's" in res["crops"][1]["errors"][0] and "gt.png is missing" in res["crops"][2]["errors"][0]


def test_extra_files_fail_that_crop(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    (d / IDS[1] / "evil.html").write_text("<script>")
    shutil.copy(d / IDS[1] / "labels" / "gt.png", d / IDS[1] / "labels" / "not-in-binding.png")
    code, res = verify(ds, d)
    assert code == 1 and [c["ok"] for c in res["crops"]] == [True, False, True, True]
    assert res["crops"][1]["errors"] == ["evil.html is not a crop file", "labels/not-in-binding.png is not a crop file"]


def test_wrong_size_png_is_that_crops_error(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    write_png(d / IDS[2] / "raw.png", np.zeros((1, 1), np.uint16), 16)
    code, res = verify(ds, d)
    assert code == 1 and [c["ok"] for c in res["crops"]] == [True, True, False, True]
    assert res["crops"][2]["errors"] == ["ValueError: raw.png is 1x1, not 256x256"]


def test_symlinks_fail_the_crop(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    outside = shutil.copy(d / IDS[0] / "raw.png", tmp_path / "outside.png")
    (d / IDS[0] / "raw.png").unlink()
    (d / IDS[0] / "raw.png").symlink_to(outside)
    shutil.move(d / IDS[3], tmp_path / "elsewhere")
    (d / IDS[3]).symlink_to(tmp_path / "elsewhere")
    code, res = verify(ds, d)
    assert code == 1 and [c["ok"] for c in res["crops"]] == [False, True, True, False]
    assert res["crops"][0]["errors"] == ["raw.png is a symlink"]
    assert res["crops"][3]["errors"] == [f"{IDS[3]} is a symlink"] and res["crops"][3]["files"] == {}


def test_malformed_report_is_a_run_level_error(ds, made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    (d / "report.json").write_text("{not json")
    code, res = verify(ds, d)
    assert code == 1 and res["n"] == 0 and "JSONDecodeError" in res["errors"][0]


def test_duplicate_checksum_under_another_crop_id_fails(ds, made, tmp_path):
    m = meta(made[1], IDS[0])
    other = {**m, "crop_id": "i1-e1-b1-000", "source": {**m["source"], "raw_index": 7}, "withdrawn": False,
             "files": {"raw.png": sha(made[1] / IDS[0] / "raw.png")}}
    code, res = verify(ds, made[1], manifest(tmp_path, other))
    assert code == 1 and [c["ok"] for c in res["crops"]] == [False, True, True, True]
    assert "i1-e1-b1-000" in res["crops"][0]["errors"][0]


def test_same_crop_id_and_checksum_in_existing_counts_as_published(ds, made, tmp_path):
    entries = [{**meta(made[1], c), "withdrawn": False, "files": {"raw.png": sha(made[1] / c / "raw.png")}}
               for c in IDS]
    code, res = verify(ds, made[1], manifest(tmp_path, *entries))
    assert code == 0 and res["ok_count"] == 4


def test_crop_avoids_existing_crops(ds, made, monkeypatch, tmp_path):
    env(monkeypatch)
    m = manifest(tmp_path, *[{**meta(made[1], c), "withdrawn": False} for c in IDS])
    code, out, rep = crop(ds, "second", 16, "--existing", str(m))
    assert code == 0 and rep["made"] >= 1 and rep["rejected_overlap"] > made[2]["rejected_overlap"]
    assert verify(ds, out, m)[0] == 0   # the same seed would have redrawn the first boxes


def test_preview_draws_label_boundaries(made, tmp_path):
    out = tmp_path / "preview"
    assert cli.main(["preview", str(made[1]), "--out", str(out)]) == 0
    assert sorted(p.parent.name for p in out.glob("*/overlay.png")) == IDS
    ov, depth = read_png(out / IDS[0] / "overlay.png")
    raw = read_png(made[1] / IDS[0] / "raw.png")[0] >> 8
    lab = read_png(made[1] / IDS[0] / "labels" / "gt.png")[0]
    assert depth == 8 and ov.shape == (256, 256, 3)
    edge = np.argwhere((lab[:, :-1] != lab[:, 1:]) & (lab[:, :-1] != 0))[0]
    inside = np.argwhere((lab[1:-1, 1:-1] == lab[:-2, 1:-1]) & (lab[1:-1, 1:-1] == lab[2:, 1:-1])
                         & (lab[1:-1, 1:-1] == lab[1:-1, :-2]) & (lab[1:-1, 1:-1] == lab[1:-1, 2:]))[0] + 1
    assert list(ov[tuple(edge)]) != [raw[tuple(edge)]] * 3
    assert list(ov[tuple(inside)]) == [raw[tuple(inside)]] * 3


def test_preview_skips_a_malformed_crop_and_draws_the_rest(made, tmp_path):
    d = shutil.copytree(made[1], tmp_path / "out")
    (d / IDS[2] / "crop.json").write_text("{not json")
    out = tmp_path / "preview"
    assert cli.main(["preview", str(d), "--out", str(out)]) == 1
    assert sorted(p.parent.name for p in out.glob("*/overlay.png")) == [IDS[0], IDS[1], IDS[3]]


def test_byte_cap_makes_nothing_and_reports_budget_exceeded(ds, monkeypatch):
    env(monkeypatch, cap=1024)
    code, out, rep = crop(ds, "capped")
    assert code == 1 and rep["made"] == 0 and "BudgetExceeded" in rep["errors"][0]
    assert not [p for p in out.iterdir() if p.is_dir()]


def test_a_raw_smaller_than_the_size_is_cropped_whole_and_verifies(tmp_path, monkeypatch):
    env(monkeypatch)
    p = tmp_path / "small.npy"
    np.save(p, (np.indices((200, 200)).sum(0) * 100).astype(np.uint16))   # a gradient passes the content filter
    b = tmp_path / "binding.yaml"
    b.write_text(yaml.safe_dump({"record": "r", "record_commit": "0", "snippets_commit": "1", "reasons": [],
                                 "raw": [{"snippet": "npy-local", "urls": [], "params": {"path": str(p)}}],
                                 "labels": []}))
    (tmp_path / "record.yaml").write_text("license: {spdx: CC0-1.0}\n")
    code = cli.main(["crop", str(b), "--snippets", str(SNAP), "--record", str(tmp_path / "record.yaml"), "--n", "4",
                     "--seed", "s", "--round", "i1-e1", "--batch", "1", "--out", str(tmp_path / "out"),
                     "--work", str(tmp_path)])
    rep = json.loads((tmp_path / "out" / "report.json").read_text())
    assert code == 0 and rep["capacity"] == 1 and rep["made"] == 1 and not rep["errors"]
    crop_dir = next(d for d in (tmp_path / "out").iterdir() if d.is_dir())
    meta = json.loads((crop_dir / "crop.json").read_text())
    assert meta["box"] == {"y": 0, "x": 0, "h": 200, "w": 200}
    assert read_png(crop_dir / "raw.png", 200)[0].shape == (200, 200)
    code = cli.main(["verify", str(tmp_path / "out"), "--binding", str(b), "--out", str(tmp_path / "verify.json")])
    result = json.loads((tmp_path / "verify.json").read_text())
    # a local-path raw has no URL validators to record; every size check passed
    assert result["errors"] == [] and result["crops"][0]["errors"] == ["crop.json has no source validators"], result


def test_a_label_off_its_raws_grid_is_the_reports_error_and_no_crop_is_made(tmp_path, monkeypatch):
    env(monkeypatch)
    arrays = {}
    for name, shape in (("raw", (2, 300, 300)), ("gt", (2, 300, 299))):
        np.save(tmp_path / f"{name}.npy", np.zeros(shape, np.uint16))
        arrays[name] = {"snippet": "npy-local", "urls": [], "params": {"path": str(tmp_path / f"{name}.npy")}}
    b = tmp_path / "binding.yaml"
    b.write_text(yaml.safe_dump({"record": "r", "record_commit": "0", "snippets_commit": "1", "reasons": [],
                                 "raw": [arrays["raw"]],
                                 "labels": [{**arrays["gt"], "pairs_with": 0, "label_key": "gt",
                                             "segmentation_type": "instance"}]}))
    (tmp_path / "record.yaml").write_text("technical: {arrays: [{role: raw, dtype: float32}]}\n")
    code = cli.main(["crop", str(b), "--snippets", str(SNAP), "--record", str(tmp_path / "record.yaml"), "--n", "4",
                     "--seed", "s", "--round", "i1-e1", "--batch", "1", "--out", str(tmp_path / "out"),
                     "--work", str(tmp_path)])
    rep = json.loads((tmp_path / "out" / "report.json").read_text())
    assert code == 1 and rep["made"] == 0 and len(rep["errors"]) == 1 and "label 0" in rep["errors"][0]
    assert "float32" in rep["warnings"][0]   # the record's dtype differing only warns
    assert not [d for d in (tmp_path / "out").iterdir() if d.is_dir()]


@pytest.mark.parametrize("access, search_max", [("plane", None), ("chunk", None), ("plane", 600 * 600 - 1)])
def test_crops_of_a_labelled_raw_are_taken_where_the_annotations_are(tmp_path, monkeypatch, access, search_max):
    """One 4 px annotation in a corner of plane 1. A label read by plane is searched, so the first crop holds the
    annotation and the second is where the sampler drew it; a chunked label, and one whose plane has more pixels
    than are searched (a slide's 89392 x 133280 class map was 11.9 GB), is only tested at each drawn box, which
    never finds the annotation, and the crops are random."""
    env(monkeypatch)
    if search_max:
        monkeypatch.setattr(run, "SEARCH_MAX", search_max)
    gt = np.zeros((2, 600, 600), np.uint16)
    gt[1, 10:14, 10:14] = 7
    np.save(tmp_path / "raw.npy", np.random.default_rng(0).integers(0, 4000, (2, 600, 600), np.uint16))
    np.save(tmp_path / "gt.npy", gt)
    array = {"snippet": "npy-local", "urls": []}
    b = tmp_path / "binding.yaml"
    b.write_text(yaml.safe_dump({
        "record": "r", "record_commit": "0", "snippets_commit": "1", "reasons": [],
        "raw": [{**array, "params": {"path": str(tmp_path / "raw.npy")}}],
        "labels": [{**array, "params": {"path": str(tmp_path / "gt.npy"), "access": access}, "pairs_with": 0,
                    "label_key": "gt", "segmentation_type": "semantic"}]}))
    (tmp_path / "record.yaml").write_text("license: {spdx: CC0-1.0}\n")
    out = tmp_path / "out"
    code = cli.main(["crop", str(b), "--snippets", str(SNAP), "--record", str(tmp_path / "record.yaml"), "--n", "16",
                     "--seed", "s1", "--round", "i1-e1", "--batch", "1", "--out", str(out), "--work", str(tmp_path)])
    rep = json.loads((out / "report.json").read_text())
    assert code == 0 and not rep["errors"], rep
    first = read_png(out / "i1-e1-b1-000" / "labels" / "gt.png")[0]
    if access == "plane" and not search_max:
        assert first.any() and meta(out, "i1-e1-b1-000")["plane"]["z"] == 1
        assert rep["made"] >= 2 and not read_png(out / "i1-e1-b1-001" / "labels" / "gt.png")[0].any()
        placed = [meta(out, f"i1-e1-b1-{i:03d}")["placement"] for i in range(2)]
        assert placed == ["annotation", "random"]   # crop.json says how each crop was placed
    else:   # 10 * n boxes without an annotation, then the crops a raw without labels would get
        assert rep["rejected_unlabeled"] == 40 and rep["made"] == 4
        assert {meta(out, f"i1-e1-b1-{i:03d}")["placement"] for i in range(4)} == {"random"}


def crop_local(tmp_path, raw_params: dict, label: np.ndarray | None = None, label_params: dict | None = None):
    """(exit code, out, report) of a crop of a 2x600x600 raw at tmp_path, with one semantic label when given."""
    np.save(tmp_path / "raw.npy", np.random.default_rng(0).integers(0, 4000, (2, 600, 600), np.uint16))
    array = {"snippet": "npy-local", "urls": []}
    labels = []
    if label is not None:
        np.save(tmp_path / "gt.npy", label)
        labels = [{**array, "params": {"path": str(tmp_path / "gt.npy"), **(label_params or {})}, "pairs_with": 0,
                   "label_key": "gt", "segmentation_type": "semantic"}]
    (tmp_path / "binding.yaml").write_text(yaml.safe_dump({
        "record": "r", "record_commit": "0", "snippets_commit": "1", "reasons": [],
        "raw": [{**array, "params": {"path": str(tmp_path / "raw.npy"), **raw_params}}], "labels": labels}))
    (tmp_path / "record.yaml").write_text("license: {spdx: CC0-1.0}\n")
    out = tmp_path / "out"
    code = cli.main(["crop", str(tmp_path / "binding.yaml"), "--snippets", str(SNAP), "--record",
                     str(tmp_path / "record.yaml"), "--n", "16", "--seed", "s1", "--round", "i1-e1", "--batch", "1",
                     "--out", str(out), "--work", str(tmp_path)])
    return code, out, json.loads((out / "report.json").read_text())


def test_a_plane_raw_too_large_to_hold_is_cropped_by_box(tmp_path, monkeypatch):
    """A raw read by plane whose planes pass WHOLE_PLANE_MAX, from a reader that serves a box and refuses a whole
    plane: crop asks for each crop's box, as the pyramid writer and the stage filter do."""
    env(monkeypatch)
    monkeypatch.setattr(pyramid, "WHOLE_PLANE_MAX", 600 * 600 - 1)
    code, out, rep = crop_local(tmp_path, {"access": "plane", "boxes_only": True})
    assert code == 0 and not rep["errors"] and rep["made"] == 4, rep


@pytest.mark.parametrize("annotated", ["a corner", "everywhere"])
def test_a_failed_annotation_search_places_crops_as_drawn_and_warns_once(tmp_path, monkeypatch, annotated):
    """A label read by plane whose reader refuses the whole plane the search asks for, and serves each crop's
    box. No crop was chosen for an annotation, so each is `random` whatever its label patch holds (placement says
    how a crop was chosen), the search is not asked again, and the report says once why no crop was aimed."""
    env(monkeypatch)
    gt = np.zeros((2, 600, 600), np.uint16)
    gt[1, 10:14, 10:14] = 7
    if annotated == "everywhere":
        gt[:] = 7
    code, out, rep = crop_local(tmp_path, {}, gt, {"access": "plane", "boxes_only": True})
    assert code == 0 and not rep["errors"] and rep["made"] == 4 and rep["rejected_unlabeled"] == 0, rep
    assert {meta(out, f"i1-e1-b1-{i:03d}")["placement"] for i in range(4)} == {"random"}
    held = [bool(read_png(out / f"i1-e1-b1-{i:03d}" / "labels" / "gt.png")[0].any()) for i in range(4)]
    assert all(held) if annotated == "everywhere" else not any(held)
    aiming = [warning for warning in rep["warnings"] if "aimed" in warning]
    assert len(aiming) == 1 and "(gt)" in aiming[0] and "whole planes" in aiming[0]


def test_verify_and_preview_cannot_load_snippet_code():
    code = ("import sys, mia_harness.verify, mia_harness.preview; "
            "sys.exit(any(m in sys.modules for m in ('mia_harness.loader', 'mia_harness.run')))")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
