"""A label only: the points of one CryoET Data Portal points file (`*_orientedpoint.ndjson`, `*_point.ndjson`: one
JSON object per line, `{"type": "orientedPoint", "location": {"x": .., "y": .., "z": ..}, ...}`, in voxels of a
tomogram) marked on the grid of that tomogram's MRC volume, as `zyx` instance ids.

`urls` are two files, in either order, told apart by their first bytes: the points file and the MRC tomogram the
points were placed on. Of the MRC only the 1024-byte header is read, for the grid and the voxel size; never a
voxel. `open_array` reads that header and the whole points file (text, a few hundred bytes a point) and checks
every line. A point marks one voxel with its 1-based number in the file, every other voxel is 0:

    plane  z = floor(location.z + 0.5)   the nearest section
    row    y = floor(location.y)         counted from the first row the MRC stores, as mrc-http-3 returns it
    column x = floor(location.x)

With `radius`, every voxel within that many voxels of a point's voxel is marked too (a ball). `read` paints only
the region it is asked for; nothing is kept between reads.

A point whose voxel is not on the grid (a pick at the tomogram's edge, written a few voxels beyond a face) is
refused, the error listing those points and how far off they are, or, with `outside: drop`, left out of the label:
the other points keep their numbers, and the array says which were left out (`outside`, `n_outside`).
"""
import json
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TYPES = ("orientedPoint", "point")      # the portal's point shapes that are a location and nothing this label needs
MRC_MODES = (0, 1, 2, 6, 12)            # the modes mrc-http-3 reads: this label pairs with what it opens
POINTS_MAX = 256 << 20                  # a points file is a few hundred bytes a point; more than this is not one
SHOWN = 20                              # entries listed in an error at most
OUTSIDE = ("refuse", "drop")            # params.outside: what becomes of a point whose voxel is not on the grid
Index = int | slice


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _is_points(head: bytes) -> bool:
    """Whether a file's first bytes are those of a points file: text that starts a JSON object, or nothing at all
    (a file without points). An MRC header starts with nx as a binary integer."""
    text = head[3:] if head[:3] == b"\xef\xbb\xbf" else head
    return text.lstrip(b" \t\r\n")[:1] in (b"{", b"")


def _grid(h: bytes, url: str) -> tuple[tuple[int, int, int], dict[str, float] | None]:
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, read as mrc-http-3 reads it."""
    if len(h) < 1024:
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the MRC "
                         "tomogram the points are on and the other the points file (.ndjson)")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}); one of the "
                         "two urls must be the MRC tomogram the points are on and the other the points file")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _locations(data: bytes, url: str) -> list[tuple[int, float, float, float]]:
    """(line number, x, y, z) of every point, in file order; blank lines are no points."""
    if len(data) > POINTS_MAX:
        raise ValueError(f"{url}: more than {POINTS_MAX} bytes, not a points file")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a CryoET Data Portal points "
                         "file, one JSON object per line") from None
    points: list[tuple[int, float, float, float]] = []
    other: dict[str, int] = {}          # types this snippet does not read -> lines
    for line, row in enumerate(text.split("\n"), 1):
        if not row.strip():
            continue
        try:
            obj = json.loads(row)
        except ValueError:
            raise ValueError(f"{url} line {line}: not JSON: {row[:80]!r}; this snippet reads a points file with one "
                             "JSON object per line (.ndjson)") from None
        kind = obj.get("type") if isinstance(obj, dict) else None
        if kind not in TYPES:
            other[repr(kind)[:60]] = other.get(repr(kind)[:60], 0) + 1
            continue
        at = obj.get("location")
        xyz = [at.get(a) for a in "xyz"] if isinstance(at, dict) else []
        if len(xyz) != 3 or not all(_number(v) for v in xyz):
            raise ValueError(f"{url} line {line}: the {kind} has no location with finite numbers x, y and z: "
                             f"{row[:120]!r}")
        points.append((line, float(xyz[0]), float(xyz[1]), float(xyz[2])))
    if other:
        found = ", ".join(f"{k} ({n} lines)" for k, n in list(other.items())[:SHOWN])
        raise ValueError(f"{url}: {sum(other.values())} of its lines are not points this snippet reads, a JSON "
                         f"object whose \"type\" is one of {list(TYPES)}; the file has type {found}"
                         + (f" and {len(points)} lines of those read" if points else ""))
    return points


def _beyond(voxel: tuple[int, int, int], shape: tuple[int, int, int]) -> tuple[int, str]:
    """How far a voxel (z, y, x) lies off a grid: (the most voxels beyond a face, that in words for each axis)."""
    off = [(-i, f"{-i} before {axis} 0") if i < 0 else (i - n + 1, f"{i - n + 1} past {axis} {n - 1}")
           for axis, i, n in zip("zyx", voxel, shape) if not 0 <= i < n]
    return max((d for d, _ in off), default=0), ", ".join(w for _, w in off)


class _Points:
    """zyx instance ids: point k of the file (from 1) at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the points are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, z: np.ndarray,
                 y: np.ndarray, x: np.ndarray, radius: int, n_points: int,
                 outside: tuple[tuple[int, float, float, float], ...]) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the tomogram's: the points are in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if n_points <= 65535 else "uint32")
        self._ids, self._z, self._y, self._x, self._radius = ids, z, y, x, radius
        self.n_points: int = n_points                           # the points of the file; the ids run 1..n_points
        self.outside: tuple[tuple[int, float, float, float], ...] = outside   # (line, x, y, z) of each one left out
        self.n_outside: int = len(outside)                      # n_points - n_outside points are in the label

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxels, and the lower id of two equally near: each voxel is decided alone, so a
        region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's point
        for i in near.tolist():                                          # in file order: the lower id first
            dz, yc, xc = int(self._z[i]) - k, int(self._y[i]), int(self._x[i])
            reach = math.isqrt(r * r - dz * dz)                          # the ball's radius on this plane
            ya, yb = max(yc - reach, y0), min(yc + reach + 1, y1)
            xa, xb = max(xc - reach, x0), min(xc + reach + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = yy * yy + xx * xx + dz * dz
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= r * r) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._ids[i]
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if not ys.size or not xs.size:
            return np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        y0, x0 = int(ys.min()), int(xs.min())

        def plane(k: int) -> np.ndarray:
            box = self._paint(k, y0, int(ys.max()) + 1, x0, int(xs.max()) + 1)
            return box[np.ix_(ys - y0, xs - x0)].reshape(rows.shape + cols.shape)

        if planes.ndim == 0:
            return plane(int(planes))
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = plane(k)
        return out


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    rule = src.params.get("outside", "refuse")
    if rule not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {list(OUTSIDE)}, got {rule!r}: 'refuse' (the default) raises "
                         "when a point's voxel is not on the tomogram's grid and lists those points, 'drop' leaves "
                         "them out of the label")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the points file (.ndjson) and the MRC tomogram whose voxels "
                         f"its points are in, got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_points(h)]
    volumes = [(url, h) for url, h in heads if not _is_points(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as a points file (text, a JSON object per line); "
                         "exactly one must, and the other must be the MRC tomogram the points are on: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    table, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)
    points = _locations(_head(io, table, POINTS_MAX + 1), table)
    # x and y: the voxel the location lies in, voxel i covering [i, i + 1). z: the nearest section, a point picked on
    # section k being written with z = k (IMOD's model convention). This is the rule of
    # ndjson-points-mrc-volume-krokicki-35, kept so that a file both snippets open is the same label from both; the
    # files this one was written on have fractions in z as in x and y and show no convention (README, known limits).
    grid = (nz, ny, nx)
    at = [(k, line, (math.floor(pz + 0.5), math.floor(py), math.floor(px)), (px, py, pz))
          for k, (line, px, py, pz) in enumerate(points, 1)]            # k: the point's id, its number in the file
    inside = [p for p in at if all(0 <= i < n for i, n in zip(p[2], grid))]
    outside = [p for p in at if not all(0 <= i < n for i, n in zip(p[2], grid))]
    if outside and (rule == "refuse" or not inside):
        far = max(_beyond(p[2], grid)[0] for p in outside)
        shown = "; ".join(f"line {line} (x {px:g}, y {py:g}, z {pz:g}: {_beyond(v, grid)[1]})"
                          for _, line, v, (px, py, pz) in outside[:SHOWN])
        what = (f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} voxels (x, y, z) "
                f"of {volume}, at most {far} voxel{'s' * (far != 1)} beyond a face: {shown}"
                + (f"; and {len(outside) - SHOWN} more" if len(outside) > SHOWN else "") + ". ")
        if not inside:
            raise ValueError(what + "No point of the file is on this grid, and params.outside 'drop' would leave an "
                             "empty label: the points are not in voxels of this tomogram (bind the tomogram of the "
                             "same run and voxel spacing)")
        raise ValueError(what + "If this is the tomogram of the points' run and voxel spacing and the points listed "
                         "are a few picks just beyond its faces, set params.outside to 'drop': they are left out of "
                         f"the label and the other {len(inside)} keep their numbers. If many points are outside, or "
                         "far outside, the points are not in voxels of this tomogram: bind the tomogram of the same "
                         f"run and voxel spacing. params.outside is one of {list(OUTSIDE)}, 'refuse' by default")
    ids, z, y, x = (np.array(column, np.int64) for column in
                    ([p[0] for p in inside], *([p[2][a] for p in inside] for a in range(3))))
    return _Points(grid, voxel, ids, z, y, x, radius, len(at), tuple((line, *xyz) for _, line, _, xyz in outside))
