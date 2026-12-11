"""A label only: a triangle surface kept as a Wavefront OBJ file (text; `v x y z` vertex lines and `f a b c` face
lines), drawn as a `zyx` uint8 mask on the grid of the MRC volume the surface was modelled on: 1 in every voxel
that a face passes through, 0 elsewhere. With `fill`, the voxels whose centre the faces enclose are 1 as well.

Two urls, told apart by what they hold, in either order: the OBJ (text) and the MRC/REC volume (binary), of which
only the 1024-byte header is read, for its shape and voxel size. A vertex coordinate is an index into the volume
as stored, with a voxel's centre at the whole number:

    x -> column, y -> row, z -> section;  voxel i of an axis spans [i - 0.5, i + 0.5]

The header's origin and start fields are not applied. A voxel is marked when a face touches its closed cube: every
face is tested against every voxel of its bounding box (the separating-axis test of a triangle and a box), so no
voxel a face crosses is missed, however large the face. A centre is enclosed when a straight line from it crosses
the faces an odd number of times, as two of the three lines along x, y and z count it. `open_array` reads the
header and the whole OBJ and refuses a face that reaches outside the grid; `read` tests the faces that reach the
region it is asked for, and nothing is kept between reads.
"""
import math
import struct
from collections import Counter
from collections.abc import Iterator

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MRC_MODES = (0, 1, 2, 6, 12)            # the modes mrc-http-3 reads: this label pairs with what it opens
TEXT_MAX = 256 << 20                    # an OBJ line is about 50 bytes; a file over this is not read
IGNORED = ("vn", "vt", "vp", "g", "o", "s", "usemtl", "mtllib")    # statements that do not change where a face is
PAIRS = 1 << 18                         # (face, voxel) pairs tested at once
SHOWN = 12                              # entries listed in an error at most
Index = int | slice


def _read(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: binary, but not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}; "
                         f"it starts {h[:16]!r}). The urls are one OBJ text file and the MRC volume it was "
                         "modelled on")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _number(text: str) -> float | None:
    """A finite number, or None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _obj(text: str, url: str) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(vertices (n, 3) as x y z, triangles (m, 3) of vertex indices from 0, the line of each triangle) of an OBJ.
    A face of more than three corners is cut into the triangles (first, k, k + 1)."""
    vertices: list[tuple[float, float, float]] = []
    corners: list[tuple[int, int, int]] = []
    lines: list[int] = []
    other: Counter[str] = Counter()
    statement = ""
    for n, line in enumerate(text.splitlines(), 1):
        statement += line.split("#", 1)[0]
        if statement.endswith("\\"):            # a statement continued on the next line
            statement = statement[:-1] + " "
            continue
        fields, statement = statement.split(), ""
        if not fields:
            continue
        if fields[0] == "v":
            x, y, z = (_number(f) for f in fields[1:4]) if len(fields) >= 4 else (None, None, None)
            if x is None or y is None or z is None:
                raise ValueError(f"{url} line {n}: {line[:80]!r} is not a vertex `v x y z` with three finite numbers")
            vertices.append((x, y, z))
        elif fields[0] == "f":
            try:
                refs = [int(f.split("/")[0]) for f in fields[1:]]
            except ValueError:
                raise ValueError(f"{url} line {n}: {line[:80]!r} is not a face `f a b c ...` of vertex numbers "
                                 "(a, a/t, a/t/n or a//n)") from None
            if len(refs) < 3:
                raise ValueError(f"{url} line {n}: the face {line[:80]!r} has {len(refs)} corners, a face needs "
                                 "three or more")
            # a vertex number counts from 1; a negative one counts back from the last vertex given so far
            index = [r - 1 if r > 0 else len(vertices) + r for r in refs]
            if 0 in refs or min(index) < 0:
                raise ValueError(f"{url} line {n}: the face {line[:80]!r} names a vertex that does not exist "
                                 f"({len(vertices)} vertices are given before this line; numbers count from 1, "
                                 "negative ones back from the last)")
            for k in range(1, len(index) - 1):
                corners.append((index[0], index[k], index[k + 1]))
                lines.append(n)
        elif fields[0] in IGNORED:
            other[fields[0]] += 1
        else:
            raise ValueError(f"{url} line {n}: statement {fields[0][:20]!r} ({line[:80]!r}) is not read. This "
                             f"snippet draws the faces of an OBJ: `v` and `f` lines, with {', '.join(IGNORED)} "
                             "passed over; lines, points and free-form curves and surfaces are not drawn")
    if not vertices or not corners:
        raise ValueError(f"{url}: an OBJ surface needs `v` and `f` lines; the file has {len(vertices)} vertices and "
                         f"{len(corners)} triangles in its {len(text)} characters"
                         + (f", and {dict(other)}" if other else "") + f" (it starts {text[:60]!r})")
    triangles = np.array(corners, np.int64)
    late = np.flatnonzero((triangles >= len(vertices)).any(axis=1))
    if late.size:
        raise ValueError(f"{url} line {lines[int(late[0])]}: a face names vertex {int(triangles[late[0]].max()) + 1}"
                         f", the file has {len(vertices)} vertices")
    return np.array(vertices, np.float64), triangles, lines


class _Surface:
    """zyx uint8: 1 in every voxel whose closed cube a triangle touches and, with `fill`, in every voxel whose
    centre the triangles enclose; 0 elsewhere."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the OBJ is read at open): the harness may search it
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, corners: np.ndarray,
                 fill: bool) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel
        self._corners = corners         # (m, 3, 3): triangle, corner, (x, y, z); voxel i spans [i - 0.5, i + 0.5]
        self._fill = fill

    def _paint(self, first: np.ndarray, last: np.ndarray) -> np.ndarray:
        """The mask of the box of voxels first..last (x, y, z, both inclusive), indexed [x, y, z]."""
        out = np.zeros(last - first + 1, bool)
        for t, at in _pairs(self._corners, first, last, 0.5):
            hit = _touches(self._corners[t], at)
            out[tuple((at[hit] - first).T)] = True
        if self._fill:
            # a centre is enclosed when a ray from it crosses the triangles an odd number of times. Rays along each
            # of the three axes are counted and two of the three decide, so that a flaw of the surface (a hole, a
            # face too many) does not draw a streak along one axis
            votes = np.zeros(out.shape, np.uint8)
            for axes in ((0, 1, 2), (1, 2, 0), (2, 0, 1)):      # the ray runs along the last of the three
                odd = _odd(self._corners[:, :, axes], first[list(axes)], last[list(axes)])
                votes += np.transpose(odd, np.argsort(axes))
            out |= votes >= 2
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picked, kept = [], []
        for axis, n in zip(self.axes, self.shape):
            sel = region.get(axis, slice(None))
            kept.append(isinstance(sel, slice))
            # an int out of range raises IndexError, like numpy
            picked.append(np.arange(n)[sel] if isinstance(sel, slice) else np.array([range(n)[sel]]))
        sizes = [p.size for p, keep in zip(picked, kept) if keep]
        if not all(p.size for p in picked):
            return np.zeros(sizes, self.dtype)
        first = np.array([int(p.min()) for p in picked])        # z, y, x
        last = np.array([int(p.max()) for p in picked])
        box = self._paint(first[::-1], last[::-1]).transpose(2, 1, 0)
        return box[np.ix_(*(p - lo for p, lo in zip(picked, first)))].reshape(sizes).astype(self.dtype)


def _pairs(corners: np.ndarray, first: np.ndarray, last: np.ndarray,
           reach: float) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Each triangle with each grid point of the box first..last (inclusive) that lies within `reach` of the
    triangle's bounding box on every axis of the box (its first len(first) coordinates): (triangle indices, points
    (n, len(first))), a block of at most PAIRS at a time."""
    d = len(first)
    low = np.ceil(corners[:, :, :d].min(axis=1) - reach).astype(np.int64)
    high = np.floor(corners[:, :, :d].max(axis=1) + reach).astype(np.int64)
    near = np.flatnonzero((high >= first).all(axis=1) & (low <= last).all(axis=1))
    low, high = np.maximum(low[near], first), np.minimum(high[near], last)
    size = high - low + 1
    count = size.prod(axis=1)                               # points in each triangle's part of the box
    end = np.cumsum(count)                                  # pairs up to and with each triangle
    total = int(end[-1]) if near.size else 0
    for start in range(0, total, PAIRS):
        pair = np.arange(start, min(start + PAIRS, total))
        t = np.searchsorted(end, pair, side="right")        # the triangle of each pair
        k = pair - (end[t] - count[t])                      # the point's number within the triangle's box
        at = np.empty((pair.size, d), np.int64)
        for axis in range(d):
            at[:, axis] = low[t, axis] + k % size[t, axis]
            k = k // size[t, axis]
        yield near[t], at


def _touches(corners: np.ndarray, voxel: np.ndarray) -> np.ndarray:
    """Whether triangle k (corners[k]: 3 corners x 3 coordinates) touches the closed cube of half side 0.5 around
    voxel[k]. The pairs given already overlap on the three axes of the cube; a triangle and a cube are apart
    exactly when one of 13 axes separates them, so the 10 others are tested: the triangle's normal and the cross
    products of its three edges with the three axes (Akenine-Moller's test, with touching counted as meeting)."""
    v = corners - voxel[:, None, :]                         # relative to the cube's centre
    edges = np.roll(v, -1, axis=1) - v
    normal = np.cross(edges[:, 0], edges[:, 1])
    # a triangle with (almost) no area is a segment or a point: its normal is rounding noise and is not asked
    flat = np.abs(normal).sum(axis=1) <= 1e-9 * np.abs(edges[:, 0]).sum(axis=1) * np.abs(edges[:, 1]).sum(axis=1)
    hit = flat | (np.abs((normal * v[:, 0]).sum(axis=1)) <= 0.5 * np.abs(normal).sum(axis=1))
    for i in range(3):
        j, k = (i + 1) % 3, (i + 2) % 3
        for e in range(3):
            # the axis (unit vector i) x (edge e): its components are -edge[k] on j and edge[j] on k
            along = edges[:, e, j, None] * v[:, :, k] - edges[:, e, k, None] * v[:, :, j]
            reach = 0.5 * (np.abs(edges[:, e, j]) + np.abs(edges[:, e, k]))
            hit &= (along.min(axis=1) <= reach) & (along.max(axis=1) >= -reach)
    return hit


def _odd(corners: np.ndarray, first: np.ndarray, last: np.ndarray) -> np.ndarray:
    """Which grid points of the box first..last (u, v, w, inclusive) have an odd number of triangles above them,
    on the line through the point along w. corners: (m, 3, 3) as (u, v, w). The result is indexed [u, v, w].

    A line meets a triangle when its (u, v) is inside the triangle seen along w, by the crossing rule: a ray from
    the point along u crosses an odd number of the three edges, an edge counting when exactly one of its ends is
    above the point in v. Two triangles that share an edge get the same answer for it, so a line through a closed
    surface never falls between two of its triangles or into both."""
    size = last - first + 1
    flips = np.zeros(size, bool)                            # [u, v, k]: the points up to k of the line change side
    for t, at in _pairs(corners, first[:2], last[:2], 0.0):     # the lines that pass the triangle's (u, v) box
        tri = corners[t]
        inside = np.zeros(len(t), bool)
        for e in range(3):
            a, b = tri[:, e], tri[:, (e + 1) % 3]
            swap = a[:, 1] > b[:, 1]                        # from the lower end to the upper, whichever triangle asks
            a, b = np.where(swap[:, None], b, a), np.where(swap[:, None], a, b)
            spans = (a[:, 1] <= at[:, 1]) & (b[:, 1] > at[:, 1])
            rise = np.where(spans, b[:, 1] - a[:, 1], 1.0)
            inside ^= spans & (at[:, 0] < a[:, 0] + (at[:, 1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / rise)
        normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        inside &= normal[:, 2] != 0
        t, at, tri, normal = t[inside], at[inside], tri[inside], normal[inside]
        # where the line meets the triangle's plane
        w = tri[:, 0, 2] - ((at - tri[:, 0, :2]) * normal[:, :2]).sum(axis=1) / normal[:, 2]
        w = np.clip(w, tri[:, :, 2].min(axis=1), tri[:, :, 2].max(axis=1))     # a sliver's plane is rounding noise
        k = np.minimum(np.ceil(w).astype(np.int64) - first[2], size[2]) - 1    # the last point below the crossing
        below = k >= 0
        np.logical_xor.at(flips, (at[below, 0] - first[0], at[below, 1] - first[1], k[below]), True)
    return np.logical_xor.accumulate(flips[:, :, ::-1], axis=2)[:, :, ::-1]


def _facts(vertices: np.ndarray, triangles: np.ndarray) -> str:
    """What the surface says about itself, for the choice of `fill`."""
    middle = vertices[np.unique(triangles)].mean(axis=0)
    a, b, c = (vertices[triangles[:, k]] - middle for k in range(3))
    area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)
    volume = abs(float((a * np.cross(b, c)).sum() / 6))     # exact for a closed surface wound one way
    edges = np.sort(np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]]), axis=1)
    faces = np.unique(edges, axis=0, return_counts=True)[1]
    return (f"{len(triangles)} triangles with {len(faces)} edges, of which {int((faces == 1).sum())} belong to one "
            f"triangle only (an open border) and {int((faces > 2).sum())} to more than two; area {area:.0f} voxel "
            f"faces, and the signed volumes of the triangles add up to {volume:.0f} voxels, so a closed surface "
            f"here would bound a layer about {2 * volume / area if area else 0:.1f} voxels thick")


def open_array(src: Source, io: IO) -> Array:
    fill = src.params.get("fill")
    if fill is not None and not isinstance(fill, bool):
        raise ValueError(f"params.fill must be true or false, got {fill!r}")
    meshes, volumes, starts = [], [], []
    for url in src.urls:
        head = _read(io, url, 1024)
        if b"\0" in head:                       # binary: an MRC header always holds zero bytes, OBJ text never
            volumes.append((url, head))
            starts.append(f"{url}: binary, read as MRC")
        else:
            meshes.append(url)
            starts.append(f"{url}: text starting {head[:30]!r}, read as OBJ")
    if len(meshes) != 1 or len(volumes) != 1:
        raise ValueError(f"the urls must be exactly one OBJ text file (found {len(meshes)}) and exactly one MRC "
                         f"volume, the one the surface was modelled on (found {len(volumes)}), in either order; "
                         "got " + "; ".join(starts[:SHOWN]) + (f"; ... ({len(starts)} urls)" if len(starts) > SHOWN
                                                                 else ""))
    shape, voxel = _grid(volumes[0][1], volumes[0][0])
    data = _read(io, meshes[0], TEXT_MAX + 1)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    if text is None or "\0" in text or len(data) > TEXT_MAX:
        raise ValueError(f"{meshes[0]} is not an OBJ text file of at most {TEXT_MAX >> 20} MiB ({len(data)} bytes "
                         f"read, starting {data[:16]!r})")
    vertices, triangles, lines = _obj(text, meshes[0])
    corners = vertices[triangles]
    nz, ny, nx = shape
    size = np.array([nx, ny, nz])
    # a coordinate is a voxel index with the voxel's centre at the whole number: axis of n voxels spans -0.5 .. n - 0.5
    outside = np.flatnonzero(((corners < -0.5) | (corners > size - 0.5)).any(axis=(1, 2)))
    if outside.size:
        low, high = corners.min(axis=(0, 1)), corners.max(axis=(0, 1))
        raise ValueError(
            f"{meshes[0]}: {outside.size} of its {len(triangles)} triangles reach outside the {nx} x {ny} x {nz} "
            f"voxels (x, y, z) of {volumes[0][0]}, the first on line {lines[int(outside[0])]}. The faces span x "
            f"{low[0]:.2f} to {high[0]:.2f}, y {low[1]:.2f} to {high[1]:.2f} and z {low[2]:.2f} to {high[2]:.2f}; "
            f"read as voxel indices they must lie in x -0.5 to {nx - 0.5}, y -0.5 to {ny - 0.5} and z -0.5 to "
            f"{nz - 0.5}. The surface is not in the voxel indices of this volume (other units, another origin, or "
            "another volume), which this snippet does not convert")
    if fill is None:
        raise ValueError(
            "params.fill must be true or false. false: only the voxels a face passes through are marked, for a "
            "surface that is itself the structure (a sheet along a membrane). true: the voxels whose centre the "
            "faces enclose are marked as well, for a surface that is the boundary of the structure (the outline of "
            f"a segmented membrane, a few voxels thick, or of a solid body). {meshes[0]} has "
            + _facts(vertices, triangles))
    return _Surface(shape, voxel, corners, fill)
