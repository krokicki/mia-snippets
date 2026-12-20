"""Surface height maps, one single-page grey TIFF per surface, as one label volume on the stack they were drawn on.

A height map is a yx image z = h(y, x): each pixel holds the plane of the stack on which the surface lies in
that column of voxels, as a number that may have a fraction (float32 here: the mean of the planes that were
marked), and exactly 0 where the surface is absent. The maps say how wide and high the stack is, never how deep:
`depth` does. The label is zyx, (depth, height, width), of an unsigned integer type:

    voxel (z, y, x) = k   where map k (the k-th url, from 1) has h(y, x) > 0 and floor(h(y, x) + 0.5) == z
                      0   elsewhere

so each surface is a sheet one voxel thick. Heights are plane indices from 0, taken as stored (no shift), and a
height halfway between two planes goes to the higher one.

The maps are small (one float per pixel of a plane, compressed) and are decoded whole when the array is opened,
because what has to be refused cannot be seen in a header: a height outside the stack, and voxels that two
surfaces both land on (`collisions`, `collision_keeps`). See README.md."""
import io as bytesio
from typing import BinaryIO

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "tiff-height-maps-surface-sheets-i1625"
MAX_FILE = 256 << 20        # bytes of the largest map read: a map is one plane, and is read whole
MAX_SURFACES = int(np.iinfo(np.uint16).max)
KEEPS = ("first", "last")
SHOWN = 8                   # files or pairs listed in an error


def _name(url: str) -> str:
    return url.rsplit("::", 1)[-1].rsplit("/", 1)[-1]


def _open(io: IO, url: str) -> BinaryIO:
    try:
        return io.open(url)
    except NeedsFetch:      # a server without Range, or a deflated zip member: the whole file is staged
        return io.fetch(url).open("rb")


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _heights(io: IO, url: str) -> np.ndarray:
    """The one page of a height map as float64 (ny, nx), every sample as stored."""
    name = _name(url)
    with _open(io, url) as fh:
        if (size := fh.seek(0, 2)) > MAX_FILE:
            raise ValueError(f"{name}: {size} bytes; a height map is one plane and this snippet reads at most "
                             f"{MAX_FILE} bytes of one")
        fh.seek(0)
        data = fh.read()
    if data[:4] not in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
        raise ValueError(f"{name} is not a TIFF (starts with {data[:8]!r}); each url is one height map, a "
                         "single-page grey TIFF")
    with tifffile.TiffFile(bytesio.BytesIO(data)) as tif:
        series = tif.series[0]
        page = tif.pages[0]
        photometric = getattr(page.photometric, "name", str(page.photometric))
        if len(tif.series) != 1 or len(tif.pages) != 1 or series.axes != "YX" or photometric == "PALETTE":
            raise ValueError(f"{name}: {len(tif.pages)} page(s), tifffile axes {series.axes!r} "
                             f"{tuple(series.shape)}, photometric {photometric}; a height map is one grey page "
                             "(YX) whose samples are heights. A stack, a colour image or a palette image is "
                             "another reader's")
        if page.dtype is None or np.dtype(page.dtype).kind not in "fui":
            raise ValueError(f"{name}: samples of type {page.dtype} ({page.bitspersample} bits); a height map "
                             "holds numbers (float32 here, or whole numbers)")
        stored = np.asarray(page.asarray())
    if stored.shape != tuple(series.shape):
        raise ValueError(f"{name}: decoded as {stored.shape}, its header says {tuple(series.shape)}")
    return stored.astype(np.float64)


def _planes(h: np.ndarray, name: str) -> np.ndarray:
    """Per pixel the plane its height names, -1 where the surface is absent (exactly 0). The nearest plane; a
    height halfway between two planes goes to the higher one."""
    if not np.isfinite(h).all():
        raise ValueError(f"{name}: {int((~np.isfinite(h)).sum())} of its {h.size} heights are NaN or infinite; "
                         "this snippet reads maps in which 0 says that the surface is absent and every other "
                         "sample is a height")
    if (h < 0).any():
        raise ValueError(f"{name}: {int((h < 0).sum())} of its {h.size} heights are below 0 (the lowest is "
                         f"{h.min():g}); this snippet reads maps of plane indices from 0 in which exactly 0 says "
                         "that the surface is absent. A map that marks absence with a negative number, or counts "
                         "from another origin, is not read as if it did not")
    return np.where(h > 0, np.floor(h + 0.5), -1).astype(np.int64)


def _says(name: str, h: np.ndarray) -> str:
    """What one map says about itself: where it has a surface and between which heights."""
    on = h[h > 0]
    if not on.size:
        return f"{name}: no surface (all {h.size} heights are 0)"
    ties = int((on - np.floor(on) == 0.5).sum())
    whole = int((on == np.floor(on)).sum())
    return (f"{name}: heights {on.min():g} to {on.max():g} on {on.size} of {h.size} pixels ({whole} whole "
            f"numbers, {ties} halfway between two planes), nearest planes {int(np.floor(on.min() + 0.5))} to "
            f"{int(np.floor(on.max() + 0.5))}")


def _shared(planes: list[np.ndarray]) -> tuple[int, list[tuple[int, int, int]]]:
    """The voxels that more than one surface lands on: how many there are, and per pair of surfaces (ids from 1)
    how many the two share."""
    if len(planes) < 2:
        return 0, []
    stack = np.sort(np.stack(planes), axis=0)
    same = (stack[1:] == stack[:-1]) & (stack[1:] >= 0)     # a voxel that m surfaces claim: m - 1 in a run
    first = same.copy()
    first[1:] &= ~same[:-1]
    pairs = []
    for i in range(len(planes)):
        for j in range(i + 1, len(planes)):
            n = int(((planes[i] >= 0) & (planes[i] == planes[j])).sum())
            if n:
                pairs.append((i + 1, j + 1, n))
    return int(first.sum()), pairs


class _Sheets:
    """The surfaces of N height maps as sheets one voxel thick in a (depth, ny, nx) volume: id k on map k."""

    def __init__(self, io: IO, urls: list[str], params: dict):
        names = [_name(u) for u in urls]
        heights = [_heights(io, u) for u in urls]
        for name, h in zip(names[1:], heights[1:]):
            if h.shape != heights[0].shape:
                raise ValueError(f"{name} is {h.shape[1]} wide and {h.shape[0]} high, {names[0]} "
                                 f"{heights[0].shape[1]} wide and {heights[0].shape[0]} high: the maps of one "
                                 "array are surfaces of one stack and have its height and width")
        planes = [_planes(h, name) for h, name in zip(heights, names)]
        says = "; ".join(_says(name, h) for name, h in list(zip(names, heights))[:SHOWN])
        says += f"; ... ({len(urls)} maps)" if len(urls) > SHOWN else ""
        top = max(int(p.max()) for p in planes)
        ny, nx = heights[0].shape

        depth = params.get("depth")
        if not _whole(depth) or depth < 1:
            raise ValueError(
                f"params.depth is required: the number of planes (z) of the stack the surfaces were drawn on, "
                f"which is the raw the label pairs with; got {depth!r}. A height map does not state it. The "
                f"maps here are {nx} wide and {ny} high. {says}. Heights are plane indices from 0, so the stack "
                f"has at least {max(top + 1, 1)} planes")
        if top >= depth:
            over = [(name, int((p >= depth).sum()), int(p.max())) for name, p in zip(names, planes)
                    if p.max() >= depth]
            raise ValueError(
                f"params.depth {depth} gives the planes 0 to {depth - 1}, and "
                + "; ".join(f"{n} pixels of {name} name planes up to {m}" for name, n, m in over[:SHOWN])
                + f". {says}. Heights are read as plane indices from 0 with no shift: either the stack is deeper "
                "than params.depth, or the map counts planes from 1 (as the Zellige outputs of Zenodo 6376582 do, "
                "whose description says to take 1 off before comparing with the ground truth) and is not read by "
                "this snippet")

        count, pairs = _shared(planes)
        stated, keeps = params.get("collisions", 0), params.get("collision_keeps")
        if not _whole(stated) or stated < 0:
            raise ValueError(f"params.collisions must be a whole number, the count of voxels that more than one "
                             f"surface lands on (0 when left out); got {stated!r}. These maps have {count}")
        by_pair = "; ".join(f"surfaces {i} and {j} ({names[i - 1]}, {names[j - 1]}) share {n}"
                            for i, j, n in pairs[:SHOWN]) + (" ..." if len(pairs) > SHOWN else "")
        if stated != count:
            raise ValueError(
                f"{count} voxels are named by more than one surface (the same pixel, both heights above 0 and on "
                f"the same nearest plane){': ' + by_pair if pairs else ''}; params.collisions states {stated}. A "
                "voxel holds one id, so a collision is never resolved silently: "
                + (f"state params.collisions: {count} and params.collision_keeps: 'first' (the voxel keeps the "
                   "id of the first of its urls, the lowest) or 'last' (the highest), with the reason in the "
                   "binding" if count else "leave params.collisions and params.collision_keeps out"))
        if count and keeps not in KEEPS:
            raise ValueError(f"params.collision_keeps must say which id the {count} shared voxels keep: 'first' "
                             f"(the first of the urls that name the voxel, the lowest id) or 'last' (the highest "
                             f"id); got {keeps!r}. {by_pair}")
        if not count and keeps is not None:
            raise ValueError(f"params.collision_keeps {keeps!r} is stated, and no voxel is named by more than "
                             "one of these surfaces: leave it out")

        self.axes = "zyx"
        self.shape: tuple[int, ...] = (int(depth), ny, nx)
        self.dtype = np.dtype(np.uint8 if len(urls) <= np.iinfo(np.uint8).max else np.uint16)
        # The maps' own calibration (the OME header's PhysicalSize 1.0 um on x, y and z, X/YResolution to match) is
        # what an exporter writes for an image without one: it is not the stack's pixel size, and a z step is not
        # stated at all. The label is on the raw's grid, and the raw carries the voxel size.
        self.voxel_size_nm: dict[str, float] | None = None
        self.access = "file"        # each map is taken and decoded whole; a read then costs no bytes
        self.collisions = count
        # painted in this order, so the id a shared voxel keeps is painted last
        order = range(len(planes) - 1, -1, -1) if keeps == "first" else range(len(planes))
        self._sheets = [(k + 1, planes[k]) for k in order]

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        zs = np.arange(self.shape[0])[region.get("z", slice(None))]       # 0-d for a single plane
        ys, xs = region.get("y", slice(None)), region.get("x", slice(None))
        out: np.ndarray | None = None
        for k, plane in self._sheets:
            part = plane[ys, xs]                                          # only the columns the region covers
            on = part == zs.reshape(zs.shape + (1,) * part.ndim)
            out = np.zeros(on.shape, self.dtype) if out is None else out
            out[on] = k
        assert out is not None
        return out


def open_array(src: Source, io: IO) -> Array:
    urls = list(src.urls)
    if not urls:
        raise ValueError(f"{NAME} needs at least one url: one height map (a single-page grey TIFF) per surface, "
                         "in the order of the ids (the first url is id 1)")
    if len(urls) > MAX_SURFACES:
        raise ValueError(f"{len(urls)} urls: the ids of {len(urls)} surfaces do not fit a uint16 label")
    twice = sorted({u for u in urls if urls.count(u) > 1})
    if twice:
        raise ValueError(f"urls name {len(twice)} file(s) twice, e.g. {_name(twice[0])}: each url is one "
                         "surface and gets its own id")
    return _Sheets(io, urls, src.params)
