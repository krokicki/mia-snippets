"""A label only: neuron tracings in SWC files (text; `id type x y z radius parent` lines, parent -1 at a root),
drawn as `zyx` instance ids on the grid of the low-resolution overview TIFF of a MouseLight brain, the coarsest
level of the brain's image octree.

`urls` are told apart by what they hold, in any order: exactly one multi-page TIFF (the overview, read for its
shape only: no pixel of it), exactly one octree `transform.txt` (`ox oy oz`: the octree's origin in nm; `sx sy
sz`: the voxel size of its coarsest level in nm) and one or more SWC files. A node sits at

    position in um  = (x, y, z) of its line + the file's `# OFFSET x y z` header (0 0 0 without one)
    column, row, page = floor((position * 1000 - (ox, oy, oz)) / (sx, sy, sz))

and holds the id of its file: 1 for the first SWC url, 2 for the second, ... (`ids: folder`: one id for the
files of one folder, a neuron's axon and dendrite). With `edges`, every voxel the straight line from a node to
its parent passes through holds the id too. Every other voxel is 0. `open_array` reads the TIFF's page directory,
the transform and every SWC file, and refuses a node outside the grid; `read` paints the region it is asked for.
"""
import math
import re

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
STACK_AXES = ("ZYX", "IYX", "QYX")      # tifffile's axes of a stack of grey pages, as tiff-series-glob reads it
ORIGIN, SCALE = ("ox", "oy", "oz"), ("sx", "sy", "sz")
KEY = re.compile(r"\s*([A-Za-z_]\w*)\s*:\s*(\S*)\s*$")  # a line of transform.txt
TEXT_MAX = 256 << 20                    # an SWC line is about 55 bytes; a file over this is not a tracing
IDS = ("file", "folder")
SHOWN = 20                              # entries listed in an error at most
Index = int | slice


def _read(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _number(text: str) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _grid(io: IO, url: str) -> tuple[int, int, int]:
    """(pages, rows, columns) of a multi-page grey TIFF, the shape tiff-series-glob gives the same file. Only
    the page directories are read."""
    try:
        tif = tifffile.TiffFile(io.open(url))
    except NeedsFetch:          # a server without Range: stage the whole file
        tif = tifffile.TiffFile(io.fetch(url))
    with tif:
        s = tif.series[0]
        if len(tif.series) != 1 or s.axes not in STACK_AXES or len(tif.pages) != s.shape[0]:
            raise ValueError(f"{url}: tifffile axes {s.axes!r} {tuple(s.shape)}, {len(tif.pages)} page(s) in "
                             f"{len(tif.series)} series; the grid is taken from one multi-page grey stack with one "
                             "page per z plane, the overview default.<channel>.tif of the brain")
        nz, ny, nx = (int(n) for n in s.shape)
    return nz, ny, nx


def _transform(text: str, url: str) -> tuple[np.ndarray, np.ndarray]:
    """((ox, oy, oz), (sx, sy, sz)) in nm from an octree transform.txt: `key: value` lines."""
    found: dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        m = KEY.match(line)
        if not m:
            raise ValueError(f"{url} line {n}: {line[:80]!r} is not a `key: value` line of an octree transform.txt")
        if m.group(1) in found:
            raise ValueError(f"{url} line {n}: {m.group(1)} is given twice")
        found[m.group(1)] = m.group(2)
    values = {k: _number(found.get(k, "")) for k in ORIGIN + SCALE}
    bad = [k for k, v in values.items() if v is None or (k in SCALE and v <= 0)]
    if bad:
        raise ValueError(f"{url}: an octree transform.txt gives ox, oy, oz (origin, nm) and sx, sy, sz (voxel size "
                         f"of the coarsest level, nm, > 0) as numbers; {', '.join(bad)} missing or not such a "
                         f"number. The file has: {', '.join(f'{k}: {v[:30]}' for k, v in found.items())}")
    return np.array([values[k] for k in ORIGIN]), np.array([values[k] for k in SCALE])


def _swc(text: str, url: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[int]]:
    """(positions in um with the OFFSET added (n, 3), index of each node's parent or -1, the OFFSET, line numbers)
    of one SWC file. `#` lines are comments, of which `# OFFSET x y z` is read."""
    offset: list[float] | None = None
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
            if words[:1] == ["OFFSET"]:
                numbers = [_number(w) for w in words[1:]]
                if len(numbers) != 3 or None in numbers:
                    raise ValueError(f"{url} line {n}: {line[:80]!r} is not `# OFFSET x y z` with three numbers")
                if offset is not None:
                    raise ValueError(f"{url} line {n}: a second # OFFSET line")
                offset = [float(v) for v in numbers if v is not None]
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
                         f"(it starts {text[:60]!r}); leave an empty tracing out of the urls")
    index = np.full(len(xyz), -1, np.int64)
    for k, parent in enumerate(parents):
        if parent != -1:
            if parent not in ids:
                raise ValueError(f"{url} line {lines[k]}: parent {parent} is not a node id of the file")
            index[k] = ids[parent]
    shift = np.array(offset if offset is not None else [0.0, 0.0, 0.0])
    return np.array(xyz, np.float64) + shift, index, shift, lines


def _crossed(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The voxels that the straight segments a[k] -> b[k] pass through (positions in voxel units, voxel i spanning
    [i, i + 1)), as (segment index, voxel (m, 3)). A segment is cut where it crosses a voxel face, and each piece
    lies in the voxel of its midpoint."""
    lo = np.floor(np.minimum(a, b)).astype(np.int64)
    hi = np.floor(np.maximum(a, b)).astype(np.int64)
    every = np.arange(len(a))
    segment, t = [every, every], [np.zeros(len(a)), np.ones(len(a))]
    for k in range(3):
        count = hi[:, k] - lo[:, k]                         # faces crossed along this axis
        e = np.repeat(every, count)
        face = lo[e, k] + 1 + np.arange(e.size) - np.repeat(np.cumsum(count) - count, count)
        segment.append(e)
        t.append((face - a[e, k]) / (b[e, k] - a[e, k]))    # count > 0: the ends differ on this axis
    seg, cut = np.concatenate(segment), np.concatenate(t)
    order = np.lexsort((cut, seg))
    seg, cut = seg[order], cut[order]
    piece = seg[1:] == seg[:-1]
    e = seg[:-1][piece]
    middle = a[e] + ((cut[:-1][piece] + cut[1:][piece]) / 2)[:, None] * (b[e] - a[e])
    return e, np.clip(np.floor(middle).astype(np.int64), lo[e], hi[e])


class _Skeletons:
    """zyx instance ids: each tracing's id at the voxels of its nodes (and edges); every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tracings are read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float], ids: np.ndarray,
                 zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        # one entry per marked voxel: where two tracings meet, the lower id keeps the voxel
        nz, ny, nx = shape
        flat = (zyx[:, 0] * ny + zyx[:, 1]) * nx + zyx[:, 2]
        order = np.lexsort((ids, flat))
        flat, ids = flat[order], ids[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        self._ids = ids[first].astype(self.dtype)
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


def _folder(url: str) -> str:
    """The folder of a file url, or of a zip member inside its zip."""
    if "::" in url:
        archive, member = url.split("::", 1)
        return archive + "::" + member.rpartition("/")[0]
    return url.rpartition("/")[0]


def open_array(src: Source, io: IO) -> Array:
    edges = src.params.get("edges", False)
    if not isinstance(edges, bool):
        raise ValueError(f"params.edges must be true or false, got {edges!r}: false (default) marks the voxels of "
                         "the nodes, true also those of the straight lines from each node to its parent")
    by = src.params.get("ids", "file")
    if not isinstance(by, str) or by not in IDS:
        raise ValueError(f"params.ids must be one of {list(IDS)}, got {by!r}: file (default) gives each SWC url its "
                         "own id, folder one id to the SWC urls of one folder (a neuron's consensus.swc and "
                         "dendrite.swc)")
    tiffs, transforms, tracings, starts = [], [], [], []
    for url in src.urls:
        head = _read(io, url, 4)
        if head in TIFF_MAGIC:
            tiffs.append(url)
            starts.append(f"{url}: a TIFF")
            continue
        data = _read(io, url, TEXT_MAX + 1)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text or len(data) > TEXT_MAX:
            raise ValueError(f"{url} is neither a TIFF nor a text file of at most {TEXT_MAX >> 20} MiB (it starts "
                             f"{data[:16]!r}): the urls are one overview TIFF, one transform.txt and SWC files")
        m = [KEY.match(line) for line in text.splitlines()]
        if any(k and k.group(1) in ORIGIN + SCALE for k in m):
            transforms.append((url, text))
            starts.append(f"{url}: a transform.txt")
        else:
            tracings.append((url, text))
            starts.append(f"{url}: text starting {text[:30]!r}, read as SWC")
    if len(tiffs) != 1 or len(transforms) != 1 or not tracings:
        raise ValueError(f"the urls must be exactly one overview TIFF (found {len(tiffs)}), exactly one octree "
                         f"transform.txt with ox, oy, oz, sx, sy, sz (found {len(transforms)}) and at least one SWC "
                         f"file (found {len(tracings)}), in any order; got " + "; ".join(starts[:SHOWN])
                         + (f"; ... ({len(starts)} urls)" if len(starts) > SHOWN else ""))
    nz, ny, nx = _grid(io, tiffs[0])
    origin, scale = _transform(transforms[0][1], transforms[0][0])
    size = np.array([nx, ny, nz])
    numbers: dict[str, int] = {}                    # id of each SWC url, or of each folder
    ids, voxels = [], []
    for url, text in tracings:
        number = numbers.setdefault(_folder(url) if by == "folder" else url, len(numbers) + 1)
        um, parent, offset, lines = _swc(text, url)
        at = (um * 1000 - origin) / scale           # in voxels of the grid: voxel i spans [i, i + 1)
        voxel = np.floor(at).astype(np.int64)
        outside = np.flatnonzero(((voxel < 0) | (voxel >= size)).any(axis=1))
        if outside.size:
            k = int(outside[0])
            low, high = origin / 1000, (origin + size * scale) / 1000
            raise ValueError(
                f"{url}: {outside.size} of its {len(um)} nodes lie outside the {nx} x {ny} x {nz} voxels (x, y, z) "
                f"of {tiffs[0]}, the first on line {lines[k]} at ({um[k][0]:.3f}, {um[k][1]:.3f}, {um[k][2]:.3f}) um"
                f" (OFFSET {offset[0]:g} {offset[1]:g} {offset[2]:g} added), voxel ({at[k][0]:.1f}, {at[k][1]:.1f}, "
                f"{at[k][2]:.1f}). With {transforms[0][0]} the grid covers x {low[0]:.1f} to {high[0]:.1f}, y "
                f"{low[1]:.1f} to {high[1]:.1f} and z {low[2]:.1f} to {high[2]:.1f} um. The tracing is not of this "
                "brain, or the TIFF is not the coarsest level of the octree the transform.txt describes")
        marked = [voxel]
        if edges:
            child = np.flatnonzero((parent >= 0) & (voxel != voxel[parent]).any(axis=1))
            marked.append(_crossed(at[child], at[parent[child]])[1])
        marked = np.concatenate(marked)
        voxels.append(marked[:, ::-1])              # x, y, z -> z, y, x
        ids.append(np.full(len(marked), number, np.int64))
    voxel_size = {"z": float(scale[2]), "y": float(scale[1]), "x": float(scale[0])}
    return _Skeletons((nz, ny, nx), voxel_size, np.concatenate(ids), np.concatenate(voxels))
