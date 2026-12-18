"""What a staged artifact says about itself (staging spec §5). How it was made is the `provenance:` Zarr convention
(v0.2.0): a staging step and a check step on every group. `attributes.mia` (schema 2) keeps only what neither
OME-Zarr nor the convention carries and the reader or checker needs: the raw extent, the planned samples, the
intensity sample, the check results. stage.json is built from the same models."""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_serializer
from pydantic.dataclasses import dataclass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(config=ConfigDict(extra="forbid"))
class VoxelAxis:
    """One axis's voxel size and where it came from; `basis` and `range` say how an assumed value was chosen."""
    nm: float
    source: Literal["record", "file", "assumed", "synthetic"]
    basis: str | None = None
    range: tuple[float, float] | None = None


VOXEL_AXIS = TypeAdapter(VoxelAxis)


class Artifact(_Strict):
    """The inputs the staged artifact id hashes, as stage.json records them."""
    id: str
    levels_key: str
    binding_hash: str
    plan_digest: str
    harness_commit: str
    env_digest: str
    snippets_commit: str
    record: str
    record_commit: str


class SourceFile(_Strict):
    """One file the bytes came from: its validators when read, the snippet that read it and how."""
    url: str
    member: str | None
    validators: dict
    snippet: dict
    access: str


class Geometry(_Strict):
    """The raw extent and axis orders: what places a sparse level box in the raw volume."""
    raw_shape: list[int]    # stored (canonical) axis order
    source_axes: str        # the raw array's own axis order
    axes: str


class Plan(_Strict):
    """The samples derived from the plan rule, per split; the rule itself is a parameter of the staging step."""
    samples: dict[str, list[dict]]


class Verification(_Strict):
    """stage.json's check results: the stage's geometry check, then check-stage's schemas, coverage and digests."""
    checks: dict[str, Any] = {}
    ok: bool | None = None
    harness_commit: str | None = None
    time: str | None = None
    schemas_commit: str | None = None


class Provenance(_Strict):
    """The `mia` attribute of a raw or label multiscale group."""
    model_config = ConfigDict(extra="forbid", validate_by_name=True, serialize_by_alias=True)
    schema_version: Literal[2] = Field(2, alias="schema")   # `schema` would shadow BaseModel.schema
    segmentation_type: str | None = None
    geometry: Geometry
    plan: Plan
    statistics: dict | None = None
    checks: dict[str, Any] = {}
    # per level that is a scale of the source, by its path: the scale's factors and params; written only where
    # a level is one (`stage._Group.read_from`)
    source_scales: dict[str, dict] | None = None

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        """The fields as they are, `source_scales` left out where no level was read from a scale."""
        dumped = handler(self)
        if dumped.get("source_scales") is None:
            dumped.pop("source_scales", None)
        return dumped


def merge_geometry(checks: list[dict]) -> dict:
    """Geometry check results summed over groups; mismatches concatenated."""
    return {"samples": sum(c["samples"] for c in checks), "levels": sum(c["levels"] for c in checks),
            "mismatches": [m for c in checks for m in c["mismatches"]]}


def summary(volume_provenances: list[Provenance]) -> dict:
    """The volume root's `mia`: the groups' geometry checks merged."""
    geometry = [p.checks["geometry"] for p in volume_provenances if "geometry" in p.checks]
    return {"schema": 2, "checks": {"geometry": merge_geometry(geometry)} if geometry else {}}


# --- the `provenance:` Zarr convention -------------------------------------------------------------------------

CONVENTION = {"uuid": "0d4ef942-0f74-4187-ae72-016ddf083fe1", "name": "provenance:",
              "schema_url": "https://raw.githubusercontent.com/BioImageTools/zarr-convention-provenance/refs/tags/v0.2.0/schema.json",
              "spec_url": "https://github.com/BioImageTools/zarr-convention-provenance/blob/v0.2.0/README.md",
              "description": "The processing steps that produced or modified this node"}
HARNESS_URI = "https://github.com/JaneliaSciComp/mia-snippets"
STAGE_STEP = "Sparse OME-Zarr staging"
CHECK_STEP = "check-stage"
def _software(commit: str | None) -> dict:
    return {"name": "mia-harness", "version": commit or "unknown", "uri": HARNESS_URI}


def _times(started: str | None, ended: str | None) -> dict:
    return {k: v for k, v in (("started", started), ("ended", ended)) if v}


def stage_step(artifact: Artifact, sources: list[SourceFile], parameters: dict, *, started: str | None = None,
               ended: str | None = None) -> dict:
    """The staging step: the harness, its lockfile, the parameters as received, the record, every source file and
    the snippets that read them as inputs, the artifact id as the output."""
    step: dict = {"name": STAGE_STEP, "software": _software(artifact.harness_commit)}
    if artifact.env_digest:
        step["environment"] = {"name": "pixi.lock", "checksum": f"sha256:{artifact.env_digest}"}
        if artifact.harness_commit:
            step["environment"]["uri"] = f"{HARNESS_URI}/blob/{artifact.harness_commit}/harness/pixi.lock"
    step["parameters"] = parameters
    inputs: list[dict] = [{"id": artifact.record, "name": "record"}]
    for source in {(s.url, s.member): s for s in sources}.values():
        reference = {"uri": source.url}
        if source.member:
            reference["name"] = source.member
        if sha256 := source.validators.get("sha256"):
            reference["checksum"] = f"sha256:{sha256}"
        inputs.append(reference)
    inputs += [snippet_input(name, commit) for name, commit in sorted({(s.snippet["name"], s.snippet["commit"]) for s in sources})]
    step["inputs"] = inputs
    step["outputs"] = [{"id": artifact.id, "name": "artifact"}]
    return step | _times(started, ended)


def snippet_input(name: str, commit: str) -> dict:
    """A snippet as a step input: the file it was loaded from, pinned to its commit (the environment does not pin it)."""
    return {"uri": f"{HARNESS_URI}/blob/{commit}/snippets/{name}/snippet.py", "name": "snippet"}


def check_step(harness_commit: str | None, schemas_commit: str | None, started: str | None, ended: str | None) -> dict:
    """The check-stage step: what checked and against which schemas. A recorded check passed; a failed check leaves
    no step (the convention records what happened to the data, not how the computation went)."""
    step: dict = {"name": CHECK_STEP, "software": _software(harness_commit)}
    if schemas_commit:
        step["parameters"] = {"schemas_commit": schemas_commit}
    return step | _times(started, ended)


def convention_attributes(steps: list[dict]) -> dict:
    return {"zarr_conventions": [CONVENTION], "provenance:steps": steps}


def without_step(attributes: dict, name: str) -> dict:
    """`attributes` without the convention step named `name`; the convention keys go too when no step remains."""
    steps = [s for s in attributes.get("provenance:steps") or [] if s.get("name") != name]
    kept = {k: v for k, v in attributes.items() if k not in ("zarr_conventions", "provenance:steps")}
    return {**kept, **convention_attributes(steps)} if steps else kept


def with_step(attributes: dict, step: dict) -> dict:
    """`attributes` with `step` appended to the convention's steps, replacing an earlier step of the same name."""
    steps = [s for s in attributes.get("provenance:steps") or [] if s.get("name") != step["name"]]
    return {**attributes, **convention_attributes(steps + [step])}


def _stage_step_of(attributes: dict) -> dict:
    return next((s for s in attributes.get("provenance:steps") or [] if s.get("name") == STAGE_STEP), {})


def artifact_id_of(attributes: dict) -> str | None:
    """The artifact id a group's staging step names as its output."""
    outputs = _stage_step_of(attributes).get("outputs") or [{}]
    return outputs[0].get("id")


def record_of(attributes: dict) -> str | None:
    """The record a group's staging step names among its inputs."""
    return next((i.get("id") for i in _stage_step_of(attributes).get("inputs") or [] if i.get("name") == "record"),
                None)


class VolumeSummary(_Strict):
    """One volume as the registry reads it from stage.json (mia_buffers.register.volume_bodies)."""
    path: str
    axes: str
    shape: list[int]
    dtype: str
    voxel_size_nm: dict[str, float]
    levels: list[dict]      # factor, path, shape, scale_nm, translation_nm, origin, extent
    labels: dict[str, str]
    intensity_sample: list[list[float]]
    samples: dict[str, list[dict]]
    # how the samples were found (plan.select_samples), per split: there when the plan rule has filters, when a
    # split kept fewer crops than it owed and when the raw's crops were gathered; else absent
    selection: dict[str, dict] | None = None
    access: str | None = None   # what a read costs, as the opened raw array said in this job


def stage_json(ok: bool, errors: list[str], artifact: Artifact | None, volumes: list[VolumeSummary],
               bytes_fetched: int, digests: dict[str, str], *, verification: Verification | None = None) -> dict:
    """stage.json: the registry's index over the staged groups, built from the same models as their `mia`."""
    verification = verification or Verification()
    return {"ok": ok, "errors": list(errors), "artifact": artifact.model_dump(mode="json") if artifact else None,
            "volumes": [v.model_dump(mode="json", exclude={} if v.selection else {"selection"}) for v in volumes],
            "bytes_fetched": bytes_fetched,
            "zarr_json_sha256": dict(digests), "verification": verification.model_dump(mode="json"),
            "checks": verification.checks}
