"""The tensorizer contract: a Stack of level patches in, a Sample of arrays out, checked against describe()."""
from dataclasses import dataclass, field

import numpy as np

SPEC_VERSION = 1
# ints or the symbols "L" (levels), "C" (channels), "P" (patch edge), "D" and "T" (the sample's own voxels along z
# and t, 1 along an axis it is not placed on)
Shape = tuple[str | int, ...]


@dataclass(frozen=True)
class LevelPatch:
    """One level of a sample. A plane crop has the axes y, x; a crop with a size along t or z has those before
    them (t, z, y, x). Along t everything is counted in frames."""
    factor: int
    img: np.ndarray                        # (C, [T,] [D,] P, P), in the source dtype
    labels: dict[str, np.ndarray]          # label key -> ([T,] [D,] P, P)
    scale_nm: tuple[float, ...]            # per axis of the sample at this level; 1 along t
    translation_nm: tuple[float, ...]      # per axis of the sample at this level; along t the level's first frame
    start_px: tuple[int, ...]              # the patch's first voxel at this level, per axis of the sample


@dataclass(frozen=True)
class Stack:
    """A sample's levels. `axes` are the axes it is placed on ("yx", "zyx", "tyx" or "tzyx"), the order of each
    level's scale, translation and start. `centre_nm` holds those of space: along t a sample has a start and no
    centre. The frame and the plane of a sample that is one voxel there are in `plane`."""
    levels: list[LevelPatch]
    patch: int
    plane: dict
    centre_nm: tuple[float, ...]
    meta: dict = field(default_factory=dict)
    axes: str = "yx"


@dataclass(frozen=True)
class TensorSpec:
    """Output arrays by key: (shape with symbols, dtype name). A key ending in "/*" matches zero or more keys."""

    arrays: dict[str, tuple[Shape, str]]


Sample = dict[str, np.ndarray | dict]      # arrays plus one "meta" dict


def bbox_of(level: LevelPatch, patch: int) -> np.ndarray:
    """[[y0, x0], [y1, x1]] in nm, with t and z before y for a crop that has a size along them: the first voxel's
    position and the last voxel's (MuViT's convention), in the source volume's coordinates. Along t they are the
    crop's first and last frame."""
    start = np.asarray(level.start_px, dtype=np.float64)
    voxels = np.asarray((*level.img.shape[1:-2], patch, patch), dtype=np.float64)   # frames and planes, then the patch
    scale, shift = np.asarray(level.scale_nm), np.asarray(level.translation_nm)
    return np.stack([start * scale + shift, (start + voxels - 1) * scale + shift]).astype(np.float32)


def _resolve(shape: Shape, symbols: dict[str, int]) -> tuple[int, ...]:
    return tuple(symbols[s] if isinstance(s, str) else int(s) for s in shape)


def takes_sizes(spec: TensorSpec) -> bool:
    """Whether a tensorizer describes a sample with a size along z or t: a shape of its names "D" or "T"."""
    return any(symbol in shape for shape, _ in spec.arrays.values() for symbol in ("D", "T"))


def check_sample(sample: Sample, spec: TensorSpec, *, L: int, C: int, P: int, D: int = 1, T: int = 1) -> None:
    """Every described key is present with the declared shape and dtype; nothing undescribed is present."""
    symbols = {"L": L, "C": C, "P": P, "D": D, "T": T}
    arrays = {k: v for k, v in sample.items() if k != "meta"}
    seen = set()
    for key, (shape, dtype) in spec.arrays.items():
        want = _resolve(shape, symbols)
        matches = [k for k in arrays if k.startswith(key[:-1])] if key.endswith("/*") else [key]
        if not key.endswith("/*") and key not in arrays:
            raise ValueError(f"{key}: missing from the sample")
        for k in matches:
            got = arrays[k]
            if not isinstance(got, np.ndarray) or tuple(got.shape) != want or np.dtype(got.dtype) != np.dtype(dtype):
                raise ValueError(f"{k}: expected shape {want} dtype {dtype}, got "
                                 f"{getattr(got, 'shape', None)} {getattr(got, 'dtype', type(got).__name__)}")
            seen.add(k)
    for k in arrays:
        if k not in seen:
            raise ValueError(f"{k}: not described by describe()")
    if not isinstance(sample.get("meta", {}), dict):
        raise ValueError("meta: must be a dict")


# Channel recipes (buffers spec v0.5 §2): how a tensorizer turns the stored channels into the crop's. The plan row
# names one; the harness only needs each op's output channel count for the contract check.
RECIPE_CHANNELS = {"channel": 1, "mean": 1, "luminance": 1, "replicate": 3, "rgb": 3, "additive": 3}


def recipe_channels(recipe: dict | None, stored: int) -> int:
    """Channels a sample has after `recipe`; no recipe keeps the stored count."""
    if not recipe:
        return stored
    op = recipe.get("op")
    if op not in RECIPE_CHANNELS:
        raise ValueError(f"unknown channel recipe op {op!r}")
    return RECIPE_CHANNELS[op]
