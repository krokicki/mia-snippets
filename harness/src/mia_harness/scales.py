"""A source's own scales (SPEC §2, `Array.scales`): opened through the snippet that offers them, checked against the
array the binding names, and chosen per level of a stage whose rule asks for them (`PlanRule.use_source_multiscales`). A
level is the voxels of the scale that has exactly its factors, as the source stores them; every other level is reduced
from the bound array, and no scale is reduced further.

The worker asks a pinned harness whether it reads scales by this file's presence (`mia_buffers.jobspec`): keep
its name."""
from pathlib import Path

import numpy as np

from .api import Array, BudgetExceeded, HostNotAllowed, Source, check_array
from .binding import ArrayBinding
from .io import IO
from .loader import load_snippet, withdrawn_names
from .plan import StagePlan
from .pyramid import LevelSource, _read_yx, read_run, reads_whole_planes

CHECKED = 8        # boxes per volume each scale is checked on: a stage's first kept samples, a crop job's first crops
CHECK_EDGE = 16    # voxels of a scale one check compares along y and along x, and along z at most: fewer are too few


def _declared(offer: object, axes: str) -> tuple[dict[str, int], dict]:
    """One entry of `Array.scales` as (factor per spatial axis of the array, params). ValueError for one that is
    not `{"factors": {axis: whole number}, "params": {...}}`, scales an axis the array lacks or c, scales nothing,
    or scales y and x unequally."""
    factors, params = (offer.get("factors"), offer.get("params")) if isinstance(offer, dict) else (None, None)
    if not isinstance(factors, dict) or not isinstance(params, dict):
        raise ValueError('not {"factors": {...}, "params": {...}}')
    spatial = [axis for axis in "zyx" if axis in axes]
    if not set(factors) <= set(spatial) or not all(type(n) is int and n >= 1 for n in factors.values()):
        raise ValueError(f"factors are whole numbers along {spatial}")
    whole = {axis: factors.get(axis, 1) for axis in spatial}
    if max(whole.values()) == 1:
        raise ValueError("scales no axis")
    if whole["y"] != whole["x"]:
        # ponytail: a level scales y and x alike and so does every reduction here; a scale that does not is unused
        raise ValueError("scales y and x by different factors")
    return whole, params


class Scales:
    """The scales the reader of one bound array offers, as the harness opened them: those still in use (`kept`,
    in the order offered), and a line in `notes` for each it dropped."""

    def __init__(self, array: Array, kind: str, name: str, notes: list[str]):
        self.array, self.kind, self.name, self.notes = array, kind, name, notes
        self.kept: list[LevelSource] = []
        self.checked = False    # whether `check` has looked at a box: what a report says held was checked

    def _fits(self, scale: LevelSource, factor: int, scaled: str) -> bool:
        """Whether a level of `factor` on the axes `scaled` is `scale`: its factor on every scaled axis is the
        level's and on every other 1."""
        return scale.yx == factor and scale.z == (factor if "z" in scaled else 1)

    def source(self, factor: int, scaled: str) -> LevelSource:
        """Where a level is read: the first kept scale that has its factors; the bound array when none has."""
        return next((scale for scale in self.kept if self._fits(scale, factor, scaled)), LevelSource(self.array))

    def sources(self, plan: StagePlan) -> list[LevelSource]:
        """`source` for each level of a plan."""
        return [self.source(level.factor, plan.scaled) for level in plan.levels]

    def factors(self) -> list[dict[str, int]]:
        """The factors per spatial axis of the array of the scales that held a check, for a report: none before
        the first check."""
        return [{axis: scale.z if axis == "z" else scale.yx for axis in "zyx" if axis in self.array.axes}
                for scale in self.kept if self.checked]

    def check(self, box: dict[str, tuple[int, int]], where: str, levels: tuple[int, ...] | None = None,
              scaled: str = "zyx") -> bool:
        """Check every kept scale against the bound array on `box` (half-open, in the bound array's indices, along
        each of its axes but c; of a series the box's first frame) and drop one that the array matches better a voxel away from the index it
        declares, and one the box holds too few voxels of to tell (`_compared`): no level is read from a scale
        that was not checked. True when one was dropped. With `levels`, only the scales that are a level of those
        factors on the axes `scaled`."""
        untold: list[str] = []
        dropped, self.checked = False, True
        for scale in list(self.kept):
            if levels is not None and not any(self._fits(scale, factor, scaled) for factor in levels):
                continue
            inner = _compared(self.array, scale, box)
            shift = _better(self.array, scale, self.kind, inner, box.get("t", (None,))[0]) if inner else None
            if inner and shift is None:
                continue
            self.kept.remove(scale)
            dropped = True
            if shift is None:
                untold.append(_words(scale))
                continue
            axis, by = next(iter(shift.items()))
            self.notes.append(f"{self.name}: scale {_words(scale)} dropped: at {where} it matches the array "
                              f"better {by:+d} voxel along {axis} than at the index it declares")
        if untold:
            self.notes.append(f"{self.name}: not checked and not used, {where} holds fewer than {CHECK_EDGE} voxels "
                              f"of each along y or x: scale {'; scale '.join(untold)}")
        return dropped


def _words(scale: LevelSource) -> str:
    return f"z {scale.z}, y {scale.yx}, x {scale.yx} ({scale.params})"


def open_scales(array: Array, bound: ArrayBinding, kind: str, name: str, snapshot: Path, io: IO,
                notes: list[str]) -> Scales:
    """The scales `array` offers, each opened by its snippet's `open_array` with the binding's params updated by
    the scale's. One is kept only when it is declared as SPEC §2 says and opens with the array's axes and data
    type and the shape its factors give (the array's over the factor, rounded up); any other is a line in `notes`
    and the job goes on."""
    scales = Scales(array, kind, name, notes)
    offered = getattr(array, "scales", None)
    if not offered:
        return scales
    if reads_whole_planes(array):
        # ponytail: an array read by whole planes shares one read of a plane among its levels (`chunk_blocks`), so
        # every level is read from it; give each source its own planes there if such a reader ever offers scales
        notes.append(f"{name}: read by whole planes, the scales its reader offers are not used")
        return scales
    withdrawn = withdrawn_names(snapshot)
    for offer in offered if isinstance(offered, list) else [offered]:
        try:
            factors, params = _declared(offer, array.axes)
            params = {**bound.params, **params}
            opened = load_snippet(snapshot, bound.snippet, withdrawn, params).open_array(
                Source(tuple(bound.urls), params), io)
            check_array(opened)
            want = tuple(-(-n // factors.get(axis, 1)) for axis, n in zip(array.axes, array.shape))   # c and t whole
            found = (opened.axes, tuple(opened.shape), np.dtype(opened.dtype))
            if found != (array.axes, want, np.dtype(array.dtype)):
                raise ValueError(f"opens as {found[0]} {list(found[1])} {found[2].name}, where its factors on "
                                 f"{array.axes} {list(array.shape)} give {list(want)} {np.dtype(array.dtype).name}")
            if reads_whole_planes(opened):
                raise ValueError("is read by whole planes")
        except (BudgetExceeded, HostNotAllowed):
            raise
        except Exception as error:   # snippet code can raise anything; a scale that cannot be used is not used
            notes.append(f"{name}: scale {str(offer)[:200]} dropped: {type(error).__name__}: {error}")
            continue
        scales.kept.append(LevelSource(opened, factors.get("z", 1), factors["y"], dict(offer["params"])))
    return scales


def _read_box(array: Array, box: dict[str, tuple[int, int]], frame: int | None = None) -> np.ndarray:
    """Channel 0 of `array` over `box` as (z, y, x), one plane deep for an array without z; of a series, `frame`."""
    outer = ({"t": frame} if "t" in array.axes else {}) | ({"c": 0} if "c" in array.axes else {})
    rows, cols = slice(*box["y"]), slice(*box["x"])
    if "z" not in array.axes:
        return _read_yx(array, outer, rows, cols)[None]
    return np.stack(list(read_run(array, outer, range(*box["z"]), rows, cols)))


def _compared(finest: Array, scale: LevelSource, box: dict[str, tuple[int, int]]) -> dict[str, tuple[int, int]]:
    """The part of `box` a scale is compared with the array on, in the array's indices: the whole blocks of the
    scale's factors inside it, CHECK_EDGE of them along an axis at most; along z a box thinner than a block is the
    block it lies in. Empty when that is fewer than CHECK_EDGE blocks along y or x, or none along z: a few voxels
    of a scale match a neighbour as well as their own place by chance."""
    size = dict(zip(finest.axes, finest.shape))
    inner: dict[str, tuple[int, int]] = {}
    for axis in (axis for axis in "zyx" if axis in size):
        step = scale.z if axis == "z" else scale.yx
        low, high = -(-box[axis][0] // step) * step, min(box[axis][1], size[axis]) // step * step
        if axis == "z" and high <= low:
            low = box[axis][0] // step * step
            high = low + step if low + step <= size[axis] else low
        high = min(high, low + CHECK_EDGE * step)
        if high <= low or (axis != "z" and high - low < CHECK_EDGE * step):
            return {}
        inner[axis] = (low, high)
    return inner


def _better(finest: Array, scale: LevelSource, kind: str, inner: dict[str, tuple[int, int]],
            frame: int | None = None) -> dict[str, int] | None:
    """Where `finest` matches `scale` better than at the index the scale declares: {axis: -1 or 1}, one voxel of
    the scale away, or None when the declared index matches at least as well as every such neighbour.

    `inner` (`_compared`) is read from `finest` (of a series, at `frame`) and cut into the scale's blocks, and the scale is read at the same
    index and one voxel off along each axis it scales. A raw is compared by the summed absolute difference from
    the block's mean. A label is compared by the count of voxels whose id its block holds: a source may take a
    block's first voxel, its middle one or its most frequent id, and each is in the block."""
    coarse = dict(zip(scale.array.axes, scale.array.shape))
    per = {axis: scale.z if axis == "z" else scale.yx for axis in inner}
    fine = _read_box(finest, inner, frame)
    steps = [per.get(axis, 1) for axis in "zyx"]
    blocks = fine.reshape([n for extent, step in zip(fine.shape, steps) for n in (extent // step, step)])
    counts = blocks.shape[0::2]
    want = None if kind == "label" else blocks.mean(axis=(1, 3, 5), dtype=np.float64)
    first = {axis: low // per[axis] for axis, (low, _) in inner.items()}
    # the scale's voxels at the same index, with one more on each side along an axis it scales, where it has them
    margin = {axis: (max(first[axis] - (per[axis] > 1), 0),
                     min(first[axis] + count + (per[axis] > 1), coarse[axis]))
              for axis, count in zip([axis for axis in "zyx" if axis in per], counts[-len(per):])}
    got = _read_box(scale.array, margin, frame)

    def score(shift: dict[str, int]) -> float | None:
        """How far the scale, read `shift` voxels off, is from the array (less is closer); None where the scale
        has no voxels there."""
        cut = [slice(None)] * 3
        for axis, count in zip("zyx", counts):
            if axis not in per:
                continue
            start = first[axis] + shift.get(axis, 0) - margin[axis][0]
            if start < 0 or start + count > margin[axis][1] - margin[axis][0]:
                return None
            cut["zyx".index(axis)] = slice(start, start + count)
        part = got[tuple(cut)]
        if want is None:
            return -float(np.count_nonzero((blocks == part[:, None, :, None, :, None]).any(axis=(1, 3, 5))))
        return float(np.nansum(np.abs(part.astype(np.float64) - want)))

    shifts = [{axis: by} for axis, step in per.items() if step > 1 for by in (-1, 1)]
    scored = [(found, n) for n, shift in enumerate(shifts) if (found := score(shift)) is not None]
    closest, n = min(scored, default=(None, 0))
    return shifts[n] if closest is not None and closest < score({}) else None
