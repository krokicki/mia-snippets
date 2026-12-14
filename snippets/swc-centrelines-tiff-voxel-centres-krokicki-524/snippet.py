"""A label only: centre lines in SWC files (text; `id type x y z radius parent` lines, parent -1 at a root) whose
coordinates are voxel indices of one TIFF stack, drawn as a `zyx` label on the grid of that stack.

`urls`, told apart by what they hold, in any order: exactly one TIFF (read for its grid only: tifffile's first
series, as the raw's reader takes it, never a pixel) and one or more SWC files, each a plain url, a zip member or
a glob over a zip's members. x is the column, y the row and z the page, and a whole number is the centre of a
voxel: the node at x, y, z marks the voxel

    column, row, page = floor((x, y, z) + 0.5)

so voxel i of an axis, counted from 0 as the array is indexed, holds i - 0.5 <= x < i + 0.5 (measured on the
blocks this was written for, see the README; an SWC whose whole numbers are voxel corners is not this snippet's).
With `edges`, every voxel the straight line from a node to its parent passes through is marked too. `ids` says
what a marked voxel holds: 1 (`one`, the default: a semantic centre line) or the number of its tree (`tree`: a
root and every node below it, numbered from 1 in the order of the root lines). Every other voxel is 0.
`open_array` reads the TIFF's series and every SWC file and refuses a node outside the grid; `read` paints the
region it is asked for.
"""
import math
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
PAGES = "ZQI"                           # tifffile's letters for an axis of grey pages: depth, unknown, sequence
TEXT_MAX = 64 << 20                     # an SWC line is about 40 bytes; a file over this is not a centre line
IDS = {"one": "every marked voxel is 1, whatever its file or tree",
       "tree": "a marked voxel holds the number of its tree (a root, parent -1, and every node below it), the "
               "trees numbered from 1 in the order of their root lines, through the SWC urls in their order"}
SHOWN = 20                              # entries listed in an error at most
Index = int | slice
T = TypeVar("T")


def _from(io: IO, url: str, take: Callable[[BinaryIO], T]) -> T:
    """What `take` reads from the file at url: by range, or from the whole file where ranges won't do."""
    try:
        with io.open(url) as f:
            return take(f)
    except NeedsFetch:          # a deflated zip member, a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return take(f)


def _start(f: BinaryIO) -> bytes:
    """The 4 bytes of a TIFF's magic, or the file up to one byte past TEXT_MAX."""
    head = f.read(4)
    return head if head in TIFF_MAGIC else head + f.read(TEXT_MAX + 1 - len(head))


def _grid(f: BinaryIO, url: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of a TIFF that holds one grey stack: its first series as tifffile reads it, the
    axes of size 1 dropped. Only the header and the page directories are read."""
    with tifffile.TiffFile(f) as tif:
        series = tif.series[0]
        axes, shape = series.axes, tuple(int(n) for n in series.shape)
    kept = [(a, n) for a, n in zip(axes, shape) if n > 1 or a in "YX"]
    if len(kept) != 3 or kept[0][0] not in PAGES or [a for a, _ in kept[1:]] != ["Y", "X"]:
        raise ValueError(f"{url}: the TIFF's first series has axes {axes!r} and shape {shape}; the grid is taken "
                         "from a stack of grey pages, three axes above size 1 with tifffile's letters Z, Q or I "
                         "(pages), Y (rows) and X (columns), the pages read as z. A single plane, colour samples "
                         "or a channel axis is not a grid this snippet draws on")
    return kept[0][1], kept[1][1], kept[2][1]


def _number(text: str) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _swc(text: str, url: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(x, y, z of each node as the file gives them (n, 3), index of each node's parent or -1, line numbers) of
    one SWC file. `#` lines are comments."""
    ids: dict[int, int] = {}
    xyz: list[tuple[float, float, float]] = []
    parents: list[int] = []
    lines: list[int] = []
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            words = line.lstrip("#").split()
            if words[:1] == ["OFFSET"] and any(_number(w) != 0 for w in words[1:]):
                raise ValueError(f"{url} line {n}: {line[:80]!r} shifts the nodes of the file by an offset, so "
                                 "they are not voxels of a TIFF as they stand; this snippet adds no offset")
            continue
        fields = line.split()
        try:
            if len(fields) < 7:
                raise ValueError
            node, parent = int(fields[0]), int(fields[6])
        except ValueError:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not an SWC node `id type x y z radius parent` (id "
                             "and parent whole numbers)") from None
        x, y, z = (_number(f) for f in fields[2:5])
        if x is None or y is None or z is None:
            raise ValueError(f"{url} line {n}: x, y, z are not three finite numbers: {fields[2:5]}")
        if node in ids:
            raise ValueError(f"{url} line {n}: node id {node} is also on line {lines[ids[node]]}")
        ids[node] = len(xyz)
        xyz.append((x, y, z))
        parents.append(parent)
        lines.append(n)
    if not xyz:
        raise ValueError(f"{url}: no node line `id type x y z radius parent` in its {len(text)} characters "
                         f"(it starts {text[:60]!r}); leave an empty file out of the urls")
    index = np.full(len(xyz), -1, np.int64)
    for k, parent in enumerate(parents):
        if parent != -1:
            if parent not in ids:
                raise ValueError(f"{url} line {lines[k]}: parent {parent} is not a node id of the file")
            index[k] = ids[parent]
    return np.array(xyz, np.float64), index, lines


def _trees(parent: np.ndarray, lines: list[int], url: str) -> np.ndarray:
    """The number of each node's tree, from 1 in the order of the root lines: every node is followed up its
    parents to a root."""
    n = len(parent)
    top = np.where(parent >= 0, parent, np.arange(n))       # a root points at itself
    for _ in range(max(n, 2).bit_length()):                 # each pass doubles how far up a node has looked
        top = top[top]
    astray = np.flatnonzero(parent[top] != -1)
    if astray.size:
        k = int(astray[0])
        raise ValueError(f"{url}: {astray.size} of its {n} nodes reach no root (parent -1) through their parents, "
                         f"the first on line {lines[k]}: the parents run in a circle, so the file's trees cannot "
                         "be numbered")
    number = np.zeros(n, np.int64)
    roots = np.flatnonzero(parent == -1)
    number[roots] = np.arange(1, roots.size + 1)
    return number[top]


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(the voxels (m, 3) that the straight segments a[k] -> b[k] enter after the voxel of a[k], up to that of
    b[k]; the k of each). Positions are in grid units, voxel i spanning [i, i + 1). A segment is followed from
    face to face: each voxel face it crosses moves it one voxel along that face's axis, in the order of the
    crossings, so the voxels of a segment are connected face to face. (Through a voxel edge or corner it crosses
    two or three faces at once; they are taken in the order x, y, z, through a voxel the line touches there.)"""
    start, end = np.floor(a).astype(np.int64), np.floor(b).astype(np.int64)
    step, faces = np.sign(end - start), np.abs(end - start)     # per axis: the direction, the faces crossed
    every = np.arange(len(a))
    segment, cut, axis = [], [], []
    for k in range(3):
        e = np.repeat(every, faces[:, k])
        nth = np.arange(e.size) - np.repeat(np.cumsum(faces[:, k]) - faces[:, k], faces[:, k])
        face = np.where(step[e, k] > 0, start[e, k] + 1 + nth, start[e, k] - nth)
        segment.append(e)
        cut.append((face - a[e, k]) / (b[e, k] - a[e, k]))  # faces > 0: the ends differ on this axis
        axis.append(np.full(e.size, k))
    seg, t, ax = np.concatenate(segment), np.concatenate(cut), np.concatenate(axis)
    order = np.lexsort((ax, t, seg))
    seg, ax = seg[order], ax[order]
    move = np.zeros((seg.size, 3), np.int64)
    move[np.arange(seg.size), ax] = step[seg, ax]
    moved = np.cumsum(move, axis=0)                         # over all segments in a row ...
    new = np.ones(seg.size, bool)
    new[1:] = seg[1:] != seg[:-1]
    before = (moved - move)[new]                            # ... less what the segments before this one moved
    return start[seg] + moved - before[np.cumsum(new) - 1], seg


class _CentreLines:
    """zyx ids: the id of each marked voxel (a node's, or one on an edge); every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the SWC files are read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # an SWC states no unit; the size of a voxel is the raw's to say

    def __init__(self, shape: tuple[int, int, int], dtype: np.dtype, ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.dtype: np.dtype = dtype
        # one entry per marked voxel: where two ids meet, the lower keeps the voxel
        flat = np.ravel_multi_index((zyx[:, 0], zyx[:, 1], zyx[:, 2]), shape)
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(dtype)
        self._at = np.unravel_index(flat[first], shape)

    def read(self, region: dict[str, Index]) -> np.ndarray:
        place, sizes, kept = [], [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            to = np.full(n, -1, np.int64)               # array index -> index in the output, -1 when not read
            if isinstance(sel, slice):
                picked = np.arange(n)[sel]
                to[picked] = np.arange(picked.size)
                sizes.append(picked.size)
            else:
                to[range(n)[sel]] = 0                   # an int out of range raises IndexError, like numpy
                sizes.append(1)
            kept.append(isinstance(sel, slice))
            place.append(to)
        out = np.zeros(sizes, self.dtype)
        z, y, x = (to[at] for to, at in zip(place, self._at))
        hit = (z >= 0) & (y >= 0) & (x >= 0)
        out[z[hit], y[hit], x[hit]] = self._ids[hit]
        return out.reshape([n for n, keep in zip(sizes, kept) if keep])


def open_array(src: Source, io: IO) -> Array:
    edges = src.params.get("edges", False)
    if not isinstance(edges, bool):
        raise ValueError(f"params.edges must be true or false, got {edges!r}: false (default) marks the voxels of "
                         "the nodes, true also those of the straight lines from each node to its parent")
    how = src.params.get("ids", "one")
    if not isinstance(how, str) or how not in IDS:
        raise ValueError(f"params.ids must be one of {', '.join(repr(k) for k in IDS)}, got {how!r}. "
                         + " ".join(f"{k!r}{' (default)' if k == 'one' else ''}: {doc}." for k, doc in IDS.items()))
    tiffs, files, said = [], [], []
    for url in (u for given in src.urls for u in io.expand(given)):
        data = _from(io, url, _start)
        if data in TIFF_MAGIC:
            tiffs.append(url)
            said.append(f"{url}: a TIFF")
            continue
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text or len(data) > TEXT_MAX:
            raise ValueError(f"{url} is neither a TIFF nor a text file of at most {TEXT_MAX >> 20} MiB (it starts "
                             f"{data[:16]!r}): the urls are one TIFF stack and the SWC files drawn on its grid")
        files.append((url, text))
        said.append(f"{url}: text starting {text[:30]!r}, read as SWC")
    if len(tiffs) != 1 or not files:
        raise ValueError(f"the urls must be exactly one TIFF, the stack whose voxels the SWC coordinates count "
                         f"(found {len(tiffs)}), and at least one SWC file (found {len(files)}), in any order; got "
                         + "; ".join(said[:SHOWN]) + (f"; ... ({len(said)} urls)" if len(said) > SHOWN else ""))
    nz, ny, nx = _from(io, tiffs[0], lambda f: _grid(f, tiffs[0]))
    size = np.array([nx, ny, nz])
    ids, voxels, trees = [], [], 0
    for url, text in files:
        xyz, parent, lines = _swc(text, url)
        at = xyz + 0.5                              # grid units: voxel i spans [i, i + 1), its centre the whole
        voxel = np.floor(at).astype(np.int64)       # number i of the file
        outside = np.flatnonzero(((voxel < 0) | (voxel >= size)).any(axis=1))
        if outside.size:
            k = int(outside[0])
            low, high = xyz.min(axis=0), xyz.max(axis=0)
            raise ValueError(
                f"{url}: {outside.size} of its {len(xyz)} nodes lie outside the {nx} columns x {ny} rows x {nz} "
                f"pages of {tiffs[0]}, the first on line {lines[k]} at x {xyz[k][0]:g}, y {xyz[k][1]:g}, z "
                f"{xyz[k][2]:g}. x, y, z are read as column, row and page, a whole number the centre of a voxel, "
                f"so the grid holds x from -0.5 to below {nx - 0.5:g}, y from -0.5 to below {ny - 0.5:g} and z "
                f"from -0.5 to below {nz - 0.5:g}; the file's nodes span x {low[0]:g} to {high[0]:g}, y "
                f"{low[1]:g} to {high[1]:g}, z {low[2]:g} to {high[2]:g}. The SWC was not made in this stack, or "
                "its coordinates are not voxel indices (um, 1-based, a scaled or cropped copy of the stack)")
        number = np.ones(len(xyz), np.int64) if how == "one" else trees + _trees(parent, lines, url)
        trees += int((parent == -1).sum())
        voxels.append(voxel[:, ::-1])               # x, y, z -> z, y, x
        ids.append(number)
        if edges:
            child = np.flatnonzero((parent >= 0) & (voxel != voxel[parent]).any(axis=1))
            crossed, of = _crossed(at[child], at[parent[child]])
            voxels.append(crossed[:, ::-1])
            ids.append(number[child[of]])           # a node and its parent are of one tree
    dtype = np.dtype("uint8" if how == "one" else "uint16" if trees <= 65535 else "uint32")
    return _CentreLines((nz, ny, nx), dtype, np.concatenate(ids), np.concatenate(voxels))
