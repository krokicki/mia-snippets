"""`harness` command line (SPEC §6.1)."""
import argparse
import json
import os
import resource
import shutil
import sys
from pathlib import Path

from .api import CROP
from .check import check_stage
from .describe import PLANES, describe_arrays, describe_file
from .fetch import fetch
from .io import _split, drop_blocks, from_env
from .plan import load_plan
from .png import sample_pngs
from .preview import preview
from .provenance import VoxelAxis
from .run import crop, smoke
from .stage import stage
from .tensorize import tensorize
from .verify import verify


def _json_arg(text: str) -> dict:
    """A JSON object given inline or as a file path."""
    text = text.strip()
    return json.loads(text if text.startswith("{") else Path(text).read_text())


MEMORY_MB = 10_000   # of the 15 GB LSF gives a job of one slot, which a match job shares with its agent


def cap_memory() -> None:
    """Limit what this process may still allocate (`MIA_HARNESS_MEMORY_MB`), so a read too large for the job
    fails here as a MemoryError that the command reports, where LSF would kill the whole job, the agent that
    ran the command with it. The limit is on the writable memory the process reserves (RLIMIT_DATA) and is
    counted from what it holds now: a numeric library's threads reserve gigabytes they never touch."""
    try:
        status = Path("/proc/self/status").read_text()
    except OSError:      # no /proc: not Linux, and not a cluster job
        return
    held = next(int(line.split()[1]) for line in status.splitlines() if line.startswith("VmData:")) * 1024
    allowed = held + int(os.environ.get("MIA_HARNESS_MEMORY_MB", MEMORY_MB)) * 2**20
    soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    if soft == resource.RLIM_INFINITY or allowed < soft:
        resource.setrlimit(resource.RLIMIT_DATA, (allowed, hard))


def main(argv: list[str] | None = None) -> int:
    cap_memory()
    p = argparse.ArgumentParser(prog="harness")
    sub = p.add_subparsers(dest="cmd", required=True)
    jobs = {"smoke": "open every array, check against the record, read one patch",
            "crop": "sample and write crops (SPEC §6.2, §6.3)"}
    for name, help in jobs.items():
        s = sub.add_parser(name, help=help)
        s.add_argument("binding", type=Path)
        s.add_argument("--snippets", type=Path, required=True, help="snippet snapshot directory")
        s.add_argument("--record", type=Path, required=True)
        s.add_argument("--work", type=Path, default=Path.cwd(), help="job workspace (default: current directory)")
        s.add_argument("--size", type=int, default=CROP, help="crop edge in pixels; a smaller raw is cropped whole")
        if name == "smoke":
            s.add_argument("--out", type=Path, required=True, help="result JSON")
        else:
            s.add_argument("--n", type=int, required=True)
            s.add_argument("--seed", required=True)
            s.add_argument("--round", required=True, help="round_id, i<issue>-e<event id>")
            s.add_argument("--batch", type=int, required=True)
            s.add_argument("--out", type=Path, required=True, help="crop directory; report.json goes in it")
            s.add_argument("--existing", type=Path, help="published manifest.json")
    s = sub.add_parser("stage", help="write one sparse OME-Zarr 0.6 image per raw volume from a plan rule, labels "
                                     "alongside (staging spec §4.1)")
    s.add_argument("binding", type=Path)
    s.add_argument("--snippets", type=Path, required=True, help="snippet snapshot directory")
    s.add_argument("--record", type=Path, required=True)
    s.add_argument("--work", type=Path, default=Path.cwd(), help="job workspace (default: current directory)")
    s.add_argument("--plan", type=Path, required=True, help="plan-rule.json: the rule and the artifact id inputs")
    s.add_argument("--voxel-size", type=Path, required=True,
                   help='voxel_size.json: {"<axis>": {"nm", "source", "basis"?, "range"?}}; the file wins per axis')
    s.add_argument("--out", type=Path, required=True, help="directory for v<i>.zarr, v<i>-crops and stage.json")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--blocks", type=Path,
                   help="a directory for the blocks read by range that outlasts this job: the blocks are removed "
                        "when the stage ends well, and left for the next attempt when it fails or is killed")
    s = sub.add_parser("fetch", help="every URL of a binding into the raw cache; fetch.json has per-file outcomes")
    s.add_argument("binding", type=Path)
    s.add_argument("--record", type=Path, required=True)
    s.add_argument("--work", type=Path, default=Path.cwd(), help="job workspace (default: current directory)")
    s.add_argument("--out", type=Path, required=True, help="result JSON")
    s = sub.add_parser("list", help="the entries of a zip or of an HTTP directory index (a url ending in /), one "
                                    "per line; with ::<glob>, the file urls the glob stands for in a binding")
    s.add_argument("url")
    s.add_argument("--work", type=Path, default=Path.cwd(), help="job workspace (default: current directory)")
    s = sub.add_parser("describe", help="what a file says about itself (format, layout, channel and object names, "
                                        "metadata; no snippet code), or with --binding what the bound arrays "
                                        "measure on a few planes; JSON on stdout")
    s.add_argument("address", nargs="?", help="a url, <zip>::<member>, or a glob (its first match), as `list` "
                                              "takes them; a url ending in / is a Zarr or N5 store, or a directory")
    s.add_argument("--text", type=Path, help="write a document's text (a text file, a .docx) to this file")
    s.add_argument("--binding", type=Path, help="describe this binding's arrays instead of a file")
    s.add_argument("--snippets", type=Path, help="snippet snapshot directory (with --binding)")
    s.add_argument("--record", type=Path, help="with --binding: also smoke's checks against the record")
    s.add_argument("--planes", type=int, default=PLANES, help="planes measured per label array (with --binding)")
    s.add_argument("--work", type=Path, default=Path.cwd(), help="job workspace (default: current directory)")
    s.add_argument("--out", type=Path, help="also write the JSON here")
    s = sub.add_parser("tensorize", help="one crop descriptor through a tensorizer: sample.npz + .json (buffers spec §4)")
    s.add_argument("pyramid", type=Path, help="a staged v<i>.zarr directory (raw/ and labels/ inside)")
    s.add_argument("--tensorizers", type=Path, required=True, help="tensorizer snapshot directory")
    s.add_argument("--name", required=True)
    s.add_argument("--descriptor", required=True, help="JSON text or a path to a JSON file")
    s.add_argument("--params", help="JSON text or a path to a JSON file (default: {})")
    s.add_argument("--out", type=Path, required=True, help="sample .npz; meta goes to the same name .json")
    s.add_argument("--png", type=Path, help="also write the sample as pictures here: img-<i>.png and "
                                           "label-<key>-<i>.png per level")
    s = sub.add_parser("verify", help="SPEC §6.4 checks; loads no snippet code")
    s.add_argument("dir", type=Path)
    s.add_argument("--binding", type=Path, required=True)
    s.add_argument("--existing", type=Path, help="published manifest.json")
    s.add_argument("--size", type=int, default=CROP, help="the crop edge `crop` was given")
    s.add_argument("--out", type=Path, required=True, help="result JSON")
    s = sub.add_parser("check-stage", help="0.6 schemas, sample coverage and zarr.json digests of a stage output, "
                                           "recorded in it; loads no snippet code")
    s.add_argument("dir", type=Path, help="the directory `stage --out` wrote")
    s = sub.add_parser("preview", help="label overlay PNG per crop (SPEC §6.7)")
    s.add_argument("dir", type=Path)
    s.add_argument("--out", type=Path, required=True, help="directory for <crop_id>/overlay.png")
    args = p.parse_args(argv)
    if args.cmd == "describe" and (bool(args.address) == bool(args.binding)
                                   or bool(args.binding) != bool(args.snippets)):
        p.error("describe takes an address, or --binding with --snippets")

    if args.cmd == "verify":
        result = verify(args.dir, args.binding, args.existing, size=args.size)
        args.out.write_text(json.dumps(result, indent=2) + "\n")
        return 0 if result["ok_count"] == result["n"] and not result["errors"] else 1
    if args.cmd == "check-stage":
        report = check_stage(args.dir)
        print(json.dumps(report, indent=1))
        return 0 if report["ok"] else 1
    if args.cmd == "tensorize":
        descriptor, params = _json_arg(args.descriptor), _json_arg(args.params) if args.params else {}
        try:
            sample = tensorize(args.pyramid, descriptor, args.tensorizers, args.name, params)
        except ValueError as e:
            print(f"tensorize failed: {e}", file=sys.stderr)
            return 1
        import numpy as np
        np.savez(args.out, **{k: v for k, v in sample.items() if k != "meta"})
        args.out.with_suffix(".json").write_text(json.dumps(sample.get("meta", {}), indent=2, default=str) + "\n")
        if args.png:
            args.png.mkdir(parents=True, exist_ok=True)
            sample_pngs(sample, args.png)
        return 0
    if args.cmd == "preview":
        errors = preview(args.dir, args.out)
        print(*errors, sep="\n", file=sys.stderr)
        return 1 if errors else 0
    io = from_env(args.work)
    try:
        if args.cmd == "list":
            try:
                print(*(io.expand(args.url) if _split(args.url)[1] else io.list(args.url)), sep="\n")
            except Exception as e:      # a host the job may not reach, a 404, a glob with no match
                print(f"list failed: {type(e).__name__}: {e}", file=sys.stderr)
                return 1
            return 0
        if args.cmd == "describe":
            found = (describe_arrays(args.binding, args.snippets, args.record, io, planes=args.planes)
                     if args.binding else describe_file(args.address, io, args.text))
            text = json.dumps(found, indent=2) + "\n"
            print(text, end="")
            if args.out:
                args.out.write_text(text)
            return 0 if found["ok"] else 1
        if args.cmd == "stage":
            try:
                path = args.plan
                plan = load_plan(path)
                path = args.voxel_size
                voxel = {axis: VoxelAxis(**value) for axis, value in json.loads(path.read_text()).items()}
            except (OSError, AttributeError, TypeError, KeyError, ValueError) as e:  # incl. Validation, JSONDecode
                print(f"{path}: {type(e).__name__}: {e}", file=sys.stderr)
                return 1
            io.blocks_dir = args.blocks
            report = stage(args.binding, args.snippets, args.record, io, plan=plan, voxel=voxel, out=args.out,
                           seed=args.seed)
            for error in report["errors"]:      # stage.json holds them too; the job's log says why it failed
                print(error, file=sys.stderr)
            if report["ok"] and args.blocks:
                drop_blocks(args.blocks)   # staged: no attempt will come for them
            return 0 if report["ok"] else 1
        if args.cmd == "fetch":
            result: dict = {"ok": False, "partial": False, "bytes_fetched": io.bytes_fetched, "files": [], "errors": []}
            try:
                result = fetch(args.binding, args.record, io)
            except BaseException as e:      # the report lands even when something escapes `fetch`
                result["errors"].append(f"{type(e).__name__}: {e}")
                raise
            finally:
                args.out.write_text(json.dumps(result, indent=2) + "\n")
            return 0 if result["ok"] and not result["partial"] else 2 if result["partial"] else 1
        if args.cmd == "crop":
            return 0 if crop(args.binding, args.snippets, args.record, io, n=args.n, seed=args.seed,
                             round_id=args.round, batch=args.batch, out=args.out, existing=args.existing,
                             size=args.size)["made"] else 1
        result = smoke(args.binding, args.snippets, args.record, io, size=args.size)
    finally:
        io.close()
        shutil.rmtree(io.staging_dir, ignore_errors=True)   # §6.2: staging goes when the command exits
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    return 0 if result["ok"] else 1
