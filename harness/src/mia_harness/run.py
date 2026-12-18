"""Opening a binding's arrays, `harness smoke` and `harness crop` (SPEC §6.1-6.3)."""
import json
import os
import random
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
import yaml

from .api import CROP, Array, Source, check_array
from .binding import ArrayBinding, Binding, load_binding
from .io import IO, BudgetExceeded, HostNotAllowed, _split
from .loader import load_snippet, withdrawn_names
from .png import content_ok, encode_label, stats, stretch_raw, write_png
from .pyramid import reads_whole_planes
from .sample import OVERLAP_MAX, CropSpec, Volume, candidates, capacity, collect, effective_n, overlap_frac
from .scales import CHECKED, Scales, open_scales
from .verify import box_of, load_existing

SEARCH_MAX = 1 << 28     # pixels of the largest label plane `crop` reads whole to find an annotation


def open_arrays(binding: Binding, snapshot: Path, io: IO) -> tuple[list[Array], list[Array]]:
    """(raws, labels), each opened through its snippet from `snapshot` and passed through check_array."""
    withdrawn = withdrawn_names(snapshot)

    def open_one(b: ArrayBinding) -> Array:
        mod = load_snippet(snapshot, b.snippet, withdrawn, b.params)
        a = mod.open_array(Source(tuple(b.urls), dict(b.params)), io)
        check_array(a)
        return a

    return [open_one(b) for b in binding.raw], [open_one(b) for b in binding.labels]


def _sizes(a: Array) -> dict[str, int]:
    return dict(zip(a.axes, a.shape))


def _edge(a: Array, size: int) -> int:
    """The crop edge for a raw: `size`, or the raw's own y/x extent when it is smaller (whole-image crops)."""
    return min(size, _sizes(a)["y"], _sizes(a)["x"])


def _patch(a: Array, edge: int) -> np.ndarray:
    """An edge×edge patch at the origin of plane 0 of frame 0."""
    region = {"t": 0, "z": 0, "c": 0, "y": slice(0, edge), "x": slice(0, edge)}
    return a.read({k: v for k, v in region.items() if k in a.axes})


def check_binding(binding: Binding, record: dict, raws: list[Array], labels: list[Array]) -> tuple[list, list]:
    """(warnings, errors) for opened arrays: a dtype that is not the record's only warns, since records are
    inferred; a label that differs from its raw on any axis but c is an error, and so is one of a type a stage
    does not write (`pyramid.write_pyramid`: integers, and booleans as uint8)."""
    warnings, errors = [], []
    expected: dict[str, set[str]] = {}
    for r in (record.get("technical") or {}).get("arrays") or []:
        expected.setdefault(r.get("role"), set()).add(str(r.get("dtype")))
    for role, arrays in (("raw", raws), ("label", labels)):
        for i, a in enumerate(arrays):
            got = np.dtype(a.dtype).name
            if role not in expected:
                warnings.append(f"{role} {i}: record has no dtype for role {role!r}")
            elif got not in expected[role]:
                warnings.append(f"{role} {i}: dtype {got} is not the record's {sorted(expected[role])}")
    for i, (lb, a) in enumerate(zip(binding.labels, labels)):
        if not np.issubdtype(np.dtype(a.dtype), np.integer) and np.dtype(a.dtype) != np.bool_:
            errors.append(f"label {i}: dtype {np.dtype(a.dtype).name} is not an integer type")
        want = {k: v for k, v in _sizes(raws[lb.pairs_with]).items() if k != "c"}
        got = {k: v for k, v in _sizes(a).items() if k != "c"}
        if got != want:
            errors.append(f"label {i} {a.axes} {list(a.shape)} does not match raw {lb.pairs_with} "
                          f"{raws[lb.pairs_with].axes} {list(raws[lb.pairs_with].shape)} outside c")
    return warnings, errors


def _plane_box(a: Array, plane: dict, y: int, x: int, edge: int) -> dict[str, tuple[int, int]]:
    """An edge×edge box of `a` at (y, x) on a plane, half-open per axis but c: what a scale is checked on."""
    box = {"y": (y, y + edge), "x": (x, x + edge)}
    for axis in (axis for axis in "tz" if axis in a.axes):
        box[axis] = (plane.get(axis, 0), plane.get(axis, 0) + 1)
    return box


def smoke(binding_path: Path, snapshot: Path, record_path: Path, io: IO, *, size: int = CROP) -> dict:
    """Open every array of the binding, check them against the record and each other, and read one patch of the
    first raw and its labels. The scales those arrays offer (SPEC §2) are opened and checked against them on that
    patch (`scales.py`); one that is not what it declares is a warning."""
    out = {"ok": False, "shapes": {"raw": [], "labels": []}, "warnings": [], "errors": [], "bytes_fetched": 0}
    err = out["errors"].append
    try:
        binding = load_binding(binding_path)
        record = yaml.safe_load(Path(record_path).read_text()) or {}
        # 1. open every array through its snippet (check_array runs in open_arrays)
        raws, labels = open_arrays(binding, Path(snapshot), io)
        out["shapes"] = {"raw": [list(a.shape) for a in raws], "labels": [list(a.shape) for a in labels]}
        # 2. dtype vs the record (warnings); each label on its raw's grid (errors)
        out["warnings"], mismatched = check_binding(binding, record, raws, labels)
        out["errors"] += mismatched
        # 4. one patch from plane 0 of the first raw and its labels; no size verdict: whether a dataset serves a
        #    buffer is the buffer plan's decision (prep-and-buffering spec §12)
        if raws:
            edge = _edge(raws[0], size)
            for what, a, bound in [("raw 0", raws[0], binding.raw[0])] + [
                    (f"label {j}", labels[j], lb) for j, lb in enumerate(binding.labels) if lb.pairs_with == 0]:
                shape = _patch(a, edge).shape
                if shape != (edge, edge):
                    err(f"{what}: a {edge}x{edge} patch read back as {list(shape)}")
                    continue
                offers = open_scales(a, bound, what.split()[0], what, Path(snapshot), io, out["warnings"])
                offers.check(_plane_box(a, {}, 0, 0, edge), "the patch at the origin of plane 0")
    except HostNotAllowed as e:
        err(str(e))
        out["host_not_allowed"] = {"host": e.host, "chain": e.chain}
    except Exception as e:   # snippet code can raise anything; smoke's job is to report it
        err(f"{type(e).__name__}: {e}")
    out["bytes_fetched"] = io.bytes_fetched
    out["ok"] = not out["errors"]
    return out


def _region(a: Array, plane: dict, y, x) -> dict:
    """Region of `a` at plane and (y, x); c defaults to 0 for a label with channels paired to a raw without."""
    return {k: v for k, v in {"c": 0, **plane, "y": y, "x": x}.items() if k in a.axes}


def crop(binding_path: Path, snapshot: Path, record_path: Path, io: IO, *, n: int, seed: str, round_id: str,
         batch: int, out: Path, existing: Path | None = None, size: int = CROP) -> dict:
    """Sample and write crops to out/<crop_id>/ and out/report.json; returns the report. The arrays get smoke's
    checks first (check_binding): a label off its raw's grid is the report's error and no crop is made. Every
    other crop, from the first, is placed on an annotation when its raw has labels and the search finds one
    (`aimed`); the rest are where the sampler drew them, and crop.json's `placement` says which. Crops made before
    a BudgetExceeded, HostNotAllowed or snippet error are kept.

    The scales the arrays offer (SPEC §2) are opened and, on each of the first CHECKED crops, those of its raw and
    labels are checked against them (`scales.py`): one that is not what it declares is a warning, and the report's
    `source_scales` names per raw the factors of those that held for it and for each of its labels, where a raw
    has some: what a stage of that raw reads at most, whichever array a level is of."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    rep = {"requested_n": n, "n": 0, "capacity": 0, "made": 0, "rejected_content": 0, "rejected_overlap": 0,
           "rejected_unlabeled": 0, "bytes_fetched": 0, "source_shapes": {}, "source_access": {}, "warnings": [],
           "errors": []}
    rej = Counter()
    raw_scales: list[Scales] = []
    try:
        binding = load_binding(binding_path)
        record = yaml.safe_load(Path(record_path).read_text()) or {}
        raws, labels = open_arrays(binding, Path(snapshot), io)
        rep["warnings"], mismatched = check_binding(binding, record, raws, labels)
        rep["errors"] += mismatched
        raw_scales = [open_scales(a, b, "raw", f"raw {i}", Path(snapshot), io, rep["warnings"])
                      for i, (a, b) in enumerate(zip(raws, binding.raw))]
        label_scales = [open_scales(a, b, "label", f"label {b.label_key}", Path(snapshot), io, rep["warnings"])
                        for a, b in zip(labels, binding.labels)]
        rep["source_shapes"] = {str(i): {"axes": a.axes, "shape": list(a.shape)} for i, a in enumerate(raws)}
        rep["source_access"] = {str(i): a.access for i, a in enumerate(raws)}   # what a read of each raw costs
        vols = [Volume(i, a.axes, tuple(a.shape), a.access) for i, a in enumerate(raws)]
        edges = {i: _edge(a, size) for i, a in enumerate(raws)}   # a raw smaller than size: whole-image crops
        rep["capacity"] = capacity(vols, edges)
        rep["n"] = effective_n(n, rep["capacity"])
        prior = [box_of(e) for e in load_existing(existing) if e["record"] == binding.record]
        last = {}   # raws read by whole planes: the last plane read, {"key": (raw, plane), "plane": array}

        def patch_of(c) -> np.ndarray:
            a = raws[c.raw]
            if reads_whole_planes(a):
                key = (c.raw, sorted(c.plane.items()))
                if last.get("key") != key:
                    last.update(key=key, plane=np.asarray(a.read(_region(a, c.plane, slice(None), slice(None)))))
                p = last["plane"][c.y:c.y + c.size, c.x:c.x + c.size]
            else:   # chunk; file, which the snippet staged at open; and a plane too large to hold
                p = np.asarray(a.read(_region(a, c.plane, slice(c.y, c.y + c.size), slice(c.x, c.x + c.size))))
            if p.shape != (c.size, c.size):
                raise ValueError(f"raw {c.raw}: a {c.size}x{c.size} patch read back as {list(p.shape)}")
            return p

        def judge(c, acc) -> str | None:
            box = {"raw": c.raw, "plane": c.plane, "y": c.y, "x": c.x}
            if any(overlap_frac(box, o, c.size) > OVERLAP_MAX for o in prior + [vars(a) for a in acc]):
                return "overlap"
            patch = patch_of(c)
            if not content_ok(patch):
                return "content"
            paired = [(lb, labels[j]) for j, lb in enumerate(binding.labels) if lb.pairs_with == c.raw]
            try:
                encoded = []
                for lb, la in paired:
                    lp = np.asarray(la.read(_region(la, c.plane, slice(c.y, c.y + c.size), slice(c.x, c.x + c.size))))
                    if lp.shape != (c.size, c.size):
                        raise ValueError(f"read back as {list(lp.shape)}")
                    encoded.append(encode_label(lp, lb.segmentation_type))
            except (BudgetExceeded, HostNotAllowed):
                raise
            except Exception as e:   # this crop is lost, the run goes on
                rep["errors"].append(f"raw {c.raw} plane {c.plane} y={c.y} x={c.x}: label {lb.label_key}: "
                                     f"{type(e).__name__}: {e}")
                return "label"
            crop_id = f"{round_id}-b{batch}-{len(acc):03d}"
            d = out / crop_id
            (d / "labels").mkdir(parents=True, exist_ok=True)
            img, mapping = stretch_raw(patch)
            write_png(d / "raw.png", img, 16)
            for (lb, _), (lab, depth, _) in zip(paired, encoded):
                write_png(d / "labels" / f"{lb.label_key}.png", lab, depth)
            rb, a = binding.raw[c.raw], raws[c.raw]
            vs = {k: float(v) for k, v in a.voxel_size_nm.items()} if a.voxel_size_nm else None
            meta = {
                "record": binding.record, "record_commit": binding.record_commit,
                "licence": (record.get("license") or {}).get("spdx"),
                "source": {"raw_index": c.raw, "urls": rb.urls,
                           "validators": {u: io.validators[_split(u)[0]] for u in rb.urls
                                          if _split(u)[0] in io.validators}},
                # the frame of a series beside the plane: a saved crop is a 2D picture of one frame
                "plane": {**({"t": c.plane["t"]} if "t" in c.plane else {}), "z": c.plane.get("z"),
                          "c": c.plane.get("c")},
                "box": {"y": c.y, "x": c.x, "h": c.size, "w": c.size},
                "placement": placing["how"],   # "annotation": it had to hold one; "random": where it was drawn
                "voxel_size_nm": vs,
                "extent_um": {"h": c.size * vs["y"] / 1000, "w": c.size * vs["x"] / 1000}
                if vs and "y" in vs and "x" in vs else None,
                "source_dtype": np.dtype(a.dtype).name, "mapping": mapping, "stats": stats(patch),
                "labels": [{"label_key": lb.label_key, "segmentation_type": lb.segmentation_type, "mapping": m}
                           for (lb, _), (_, _, m) in zip(paired, encoded)],
                "snippets": [{"name": b.snippet, "commit": binding.snippets_commit}
                             for b in [rb] + [lb for lb, _ in paired]],
                "harness": {"commit": os.environ.get("MIA_HARNESS_COMMIT"),
                            "env_digest": os.environ.get("MIA_HARNESS_ENV_DIGEST")},
                "seed": seed, "batch": batch, "round_id": round_id, "crop_id": crop_id,
                "bytes_fetched": io.bytes_fetched, "source_shape": {"axes": a.axes, "shape": list(a.shape)},
            }
            (d / "crop.json").write_text(json.dumps(meta, indent=2) + "\n")
            if rep["made"] < CHECKED:
                mine = [raw_scales[c.raw]] + [label_scales[j] for j, lb in enumerate(binding.labels)
                                              if lb.pairs_with == c.raw]
                for offers in mine:
                    offers.check(_plane_box(offers.array, c.plane, c.y, c.x, c.size), f"crop {crop_id}")
            rep["made"] += 1
            return None

        def reject(c, acc):
            kind = judge(c, acc)
            rej.update([kind] if kind else [])
            return kind

        searched = {}   # the last label plane searched: {"key": (raw, plane), "mask": annotated pixels, "rows": per row}
        aim = random.Random(f"{seed}:labels")
        placing = {"how": "random"}   # how the candidate now being judged was placed: crop.json's `placement`
        unsearched = set()   # raws whose annotation search failed: their crops are placed as drawn

        def annotated(c: CropSpec) -> CropSpec | None:
            """`c` when its box holds an annotation, a nonzero pixel of a label paired with its raw. Otherwise `c`
            moved on its plane to hold a random annotated pixel, or None when there is none to move to."""
            paired = [la for la, lb in zip(labels, binding.labels) if lb.pairs_with == c.raw]
            box = slice(c.y, c.y + c.size), slice(c.x, c.x + c.size)
            if any(la.access == "chunk" or _sizes(la)["y"] * _sizes(la)["x"] > SEARCH_MAX for la in paired):
                # ponytail: a chunked label's plane, or one of more than SEARCH_MAX pixels, may not fit in memory,
                # so only the drawn box is tested and sparse annotations can use up the skips; search the label's
                # coarsest level, or a window around the draw, if that happens
                return c if any(np.any(la.read(_region(la, c.plane, *box))) for la in paired) else None
            key = (c.raw, sorted(c.plane.items()))
            if searched.get("key") != key:
                whole = slice(None), slice(None)
                mask = np.any([np.asarray(la.read(_region(la, c.plane, *whole))) != 0 for la in paired], axis=0)
                searched.update(key=key, mask=mask, rows=mask.sum(axis=1).tolist())
            mask, rows = searched["mask"], searched["rows"]
            if mask[box].any():
                return c
            if not any(rows):
                return None
            y = aim.choices(range(len(rows)), rows)[0]
            x = aim.choice(np.flatnonzero(mask[y]).tolist())

            def corner(at: int, extent: int) -> int:
                return min(max(at - aim.randrange(c.size), 0), extent - c.size)

            return replace(c, y=corner(y, mask.shape[0]), x=corner(x, mask.shape[1]))

        def aimed(cands):
            """The candidates, with every other crop (the even ones) aimed: a candidate for it passes only on an
            annotation of its raw's labels, and one whose plane (or box, for a label that is chunked or has more
            than SEARCH_MAX pixels a plane) has none is skipped. Candidates for the odd crops and of a raw without
            labels pass as drawn, and so does every candidate after 10 * n skips, so a raw whose labels are empty
            or too sparse to find still gets its crops. A raw whose search fails is not searched again: no crop of
            it was chosen for an annotation, so each passes as drawn and the report warns once."""
            for c in cands:
                if (rep["made"] % 2 or rej["unlabeled"] >= 10 * rep["n"] or c.raw in unsearched
                        or not any(lb.pairs_with == c.raw for lb in binding.labels)):
                    placing["how"] = "random"
                    yield c
                    continue
                try:
                    found = annotated(c)
                except (BudgetExceeded, HostNotAllowed):
                    raise
                except Exception as e:   # a label read that fails for the crop's own box is judge's to report
                    unsearched.add(c.raw)
                    keys = ", ".join(lb.label_key for lb in binding.labels if lb.pairs_with == c.raw)
                    rep["warnings"].append(f"raw {c.raw}: no crop is aimed at an annotation, the search of its "
                                           f"labels ({keys}) failed: {type(e).__name__}: {e}")
                    placing["how"] = "random"
                    yield c
                    continue
                if found:
                    placing["how"] = "annotation"
                    yield found
                else:
                    rej["unlabeled"] += 1

        if not mismatched:
            collect(aimed(candidates(vols, seed, size=edges)), rep["n"], reject)
    except HostNotAllowed as e:
        rep["errors"].append(str(e))
        rep["host_not_allowed"] = {"host": e.host, "chain": e.chain}
    except Exception as e:   # BudgetExceeded, and whatever snippet code raises
        rep["errors"].append(f"{type(e).__name__}: {e}")
    rep.update(rejected_content=rej["content"], rejected_overlap=rej["overlap"], rejected_unlabeled=rej["unlabeled"],
               bytes_fetched=io.bytes_fetched)
    held = {str(i): [factors for factors in offers.factors()
                     if all(factors in label_scales[j].factors()
                            for j, lb in enumerate(binding.labels) if lb.pairs_with == i)]
            for i, offers in enumerate(raw_scales)}
    if any(held.values()):
        rep["source_scales"] = held
    (out / "report.json").write_text(json.dumps(rep, indent=2) + "\n")
    return rep
