"""`harness tensorize`: a pyramid plus a crop descriptor → a Stack → a tensorizer → a checked Sample (buffers spec §4)."""
from pathlib import Path

import numpy as np

from .loader import load_snippet, withdrawn_names
from .provenance import record_of
from .pyramid import Pyramid, open_pyramid
from .tensor_api import LevelPatch, Sample, Stack, check_sample, recipe_channels, takes_sizes


def _level_index(p: Pyramid, factor: int) -> int:
    for i, lv in enumerate(p.levels):
        if lv.factor == factor:
            return i
    raise ValueError(f"level {factor} is not in the pyramid (has {[lv.factor for lv in p.levels]})")


def read_stack(pyramid_dir: Path, descriptor: dict) -> Stack:
    """The descriptor's patch at every requested level, plus every label layer: (C, P, P) per level for a plane
    crop, (C, [T,] [D,] P, P) for one with a size along t or z, the axes it is deep along."""
    pyramid_dir = Path(pyramid_dir)
    raw = open_pyramid(pyramid_dir / "raw")
    labels = {d.name: open_pyramid(d) for d in sorted((pyramid_dir / "labels").glob("*")) if (d / "zarr.json").is_file()}
    patch = int(descriptor["patch"])
    plane = descriptor.get("plane") or {}
    channel = descriptor.get("channel")
    axes = "".join(a for a in raw.axes if a in "yx" or a in (descriptor.get("size") or {}))
    levels = []
    for factor in descriptor["levels"]:
        i = _level_index(raw, factor)
        lv = raw.levels[i]
        box = raw.locate(i, descriptor)   # NotStaged propagates
        region = dict(box)
        if "c" in raw.axes:
            region["c"] = slice(None) if channel is None else int(channel)
        img = np.asarray(raw.read(i, region))
        if img.ndim == len(axes):   # no c axis, or one channel of it
            img = img[None]
        elif "t" in axes:           # stored t before c: the channels first
            img = np.moveaxis(img, 1, 0)
        found = {}
        for key, lp in labels.items():
            # located on its own, so a label chunk the stage never wrote raises NotStaged instead of reading fill
            j = _level_index(lp, factor)
            lregion = lp.locate(j, descriptor) | ({"c": 0} if "c" in lp.axes else {})
            found[key] = np.asarray(lp.read(j, lregion))
        levels.append(LevelPatch(factor, img, found, tuple(lv.scale_nm[a] for a in axes),
                                 tuple(lv.translation_nm[a] for a in axes), tuple(box[a].start for a in axes)))
    mia = raw.attrs.get("mia") or {}
    # the staging step's record input; before it, 0.6 schema 1 under artifact, 0.5 at the top level
    record = record_of(raw.attrs) or (mia.get("artifact") or {}).get("record") or mia.get("record")
    meta = {"pyramid": str(pyramid_dir), "record": record, "descriptor": descriptor}
    return Stack(levels, patch, dict(plane), tuple(float(c) for c in descriptor["centre_nm"]), meta, axes)


def tensorize(pyramid_dir: Path, descriptor: dict, snapshot: Path, name: str, params: dict) -> Sample:
    """Run the named tensorizer from `snapshot` on the descriptor's stack and check its output against describe()."""
    mod = load_snippet(Path(snapshot), name, withdrawn_names(Path(snapshot)), params, kind="tensorizers")
    spec = mod.describe(params)
    if (descriptor.get("size") or set(str(params.get("axes", "yx"))) - set("yx")) and not takes_sizes(spec):
        raise ValueError(f"tensorizer {name} describes no D or T: it takes plane crops in a buffer whose axes are "
                         f"y, x, not a crop with a size or a buffer with more axes")
    stack = read_stack(pyramid_dir, descriptor)
    sample = mod.tensorize(stack, params)
    channels = recipe_channels(params.get("channels"), stack.levels[0].img.shape[0])
    voxels = dict(zip(stack.axes, stack.levels[0].img.shape[1:]))   # the sample's size along each of its axes
    check_sample(sample, spec, L=len(stack.levels), C=channels, P=stack.patch, D=voxels.get("z", 1),
                 T=voxels.get("t", 1))
    return sample
