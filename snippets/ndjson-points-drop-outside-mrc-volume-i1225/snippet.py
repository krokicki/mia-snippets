"""A label only: the points of one CryoET Data Portal points file (`*_orientedpoint.ndjson`, `*_point.ndjson`: one
JSON object per line, `{"type": "orientedPoint", "location": {"x": .., "y": .., "z": ..}, ...}`, in voxels of a
tomogram) marked on the grid of that tomogram's MRC volume, as `zyx` instance ids. Points that lie just past the
volume's faces are left out when the binding says how far past a dropped point may lie.

`urls` are two files, in either order, told apart by their first bytes: the points file and the MRC tomogram the
points were placed on. Of the MRC only the 1024-byte header is read, for the grid and the voxel size; never a
voxel. `open_array` reads that header and the whole points file (text, a few hundred bytes a point) and checks
every line. A point marks one voxel with its 1-based number in the file, every other voxel is 0:

    plane  z = floor(location.z + 0.5)   the nearest section
    row    y = floor(location.y)         counted from the first row the MRC stores, as an MRC reader returns it
    column x = floor(location.x)

That is how ndjson-points-mrc-volume-krokicki-35 reads the same two files, and without params this snippet gives
the same array and refuses the same files. A point whose voxel is outside the volume refuses the file, and the
error lists every such point with how far past a face its location lies. `drop_outside` is that distance in
voxels up to which a point outside is left out: the other points keep their numbers, no point is moved into the
volume, and a file with a point further out, or with half its points or more outside, is still refused (a wrong
tomogram or voxel spacing). The opened array says what it did: `n_points` marked, `dropped` the points left out.

With `radius`, every voxel within that many voxels of a point's voxel is marked too (a ball). `read` paints only
the region it is asked for; nothing is kept between reads.
"""
import json
import math
import re
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TYPES = ("orientedPoint", "point")      # the portal's point shapes that are a location and nothing this label needs
MRC_MODES = (0, 1, 2, 6, 12)            # the MRC2014 modes the catalog's MRC readers open: this label pairs with one
POINTS_MAX = 256 << 20                  # a points file is a few hundred bytes a point; more than this is not one
SHOWN = 20                              # entries listed in an error at most
SPACING = re.compile(r"/VoxelSpacing(\d+(?:\.\d+)?)/")   # the portal's directory of one voxel spacing, in Angstrom
Index = int | slice
Point = tuple[int, int, int, int, int, tuple[float, float, float]]   # number, line, plane, row, column, (x, y, z)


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
    """((nz, ny, nx), voxel size in nm or None) from an MRC header, as the catalog's MRC readers read it."""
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


def _past(xyz: tuple[float, float, float], shape: tuple[int, int, int]) -> tuple[float, str]:
    """How far a location lies past the volume, in voxels, and past which face: the largest of its distances along
    x, y and z, 0 for a location inside. Along x and y the volume is [0, n), voxel i covering [i, i + 1); along z
    it is [-0.5, nz - 0.5), section k being the nearest to [k - 0.5, k + 0.5). A location exactly on a far face
    is outside by 0."""
    nz, ny, nx = shape
    px, py, pz = xyz
    return max((-px, "before the first column (x < 0)"), (px - nx, f"past the last column (x >= {nx})"),
               (-py, "before the first row (y < 0)"), (py - ny, f"past the last row (y >= {ny})"),
               (-0.5 - pz, "before the first section (z < -0.5)"),
               (pz - (nz - 0.5), f"past the last section (z >= {nz - 0.5:g})"), (0.0, ""))


def _covering(distance: float) -> float:
    """A drop_outside that covers a distance: it rounded up to a hundredth of a voxel, and never 0."""
    return max(math.ceil(distance * 100) / 100, 0.01)


def _spacings(table: str, voxel: dict[str, float] | None) -> str:
    """What the two files say of their voxel spacing, for an error about points outside: the portal keeps a points
    file under the spacing its locations are counted in, and the tomogram's header states its own."""
    under = SPACING.search(table)
    if not under or voxel is None:
        return ""
    stored, header = float(under.group(1)), voxel["x"] * 10
    same = abs(stored - header) <= 0.001 * max(stored, header)
    return (f" The points file's url is under VoxelSpacing{under.group(1)} (the portal counts a location in units "
            f"of that spacing, {stored:g} A) and the tomogram's voxels are {header:.6g} A by its header: "
            + ("the same spacing, so the locations are in voxels of a tomogram of this spacing." if same else
               f"not the same spacing, so the locations are not in this tomogram's voxels ({stored:g} / "
               f"{header:.6g} = {stored / header:.7g} of its voxels per unit); a reader with a scale reads them, "
               "not this one."))


class _Points:
    """zyx instance ids: each point's number in the file (from 1) at its voxel, or in a ball around it; every other
    voxel 0. A point that was left out has no voxel and its number is not in the array."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the points are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, ids: np.ndarray, z: np.ndarray,
                 y: np.ndarray, x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the tomogram's: the points are in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max(initial=0)) <= 65535 else "uint32")
        self._ids, self._z, self._y, self._x, self._radius = ids, z, y, x, radius   # in file order: ids ascend
        self.n_points = len(ids)                                # points marked
        self.dropped: list[dict[str, object]] = []              # points left out (params.drop_outside), in file order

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


def _shown(p: Point, shape: tuple[int, int, int]) -> str:
    distance, face = _past(p[5], shape)
    return (f"point {p[0]} on line {p[1]} (x {p[5][0]:g}, y {p[5][1]:g}, z {p[5][2]:g}: {distance:.3g} voxels "
            f"{face})")


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    limit = src.params.get("drop_outside")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                              or not math.isfinite(limit) or limit <= 0):
        raise ValueError(f"params.drop_outside must be a number of voxels > 0, got {limit!r}: how far past a face of "
                         "the volume a point may lie and be left out of the label (0.82 leaves out a point at x "
                         "630.814 of 630 columns). Without the param a point outside refuses the file, and that "
                         "error lists every such point with its distance and the value that covers them")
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
    shape, voxel = _grid(header, volume)
    nz, ny, nx = shape
    located = _locations(_head(io, table, POINTS_MAX + 1), table)
    # x and y: the voxel the location lies in, voxel i covering [i, i + 1). z: the nearest section, because a point
    # picked on section k is written with z = k (IMOD's model convention; krokicki-35's README has the evidence).
    # A point's number is its place among the file's points, whatever is left out later.
    at: list[Point] = [(k, line, math.floor(pz + 0.5), math.floor(py), math.floor(px), (px, py, pz))
                       for k, (line, px, py, pz) in enumerate(located, 1)]
    outside = [p for p in at if not (0 <= p[2] < nz and 0 <= p[3] < ny and 0 <= p[4] < nx)]
    stray = 2 * len(outside) < len(at)                  # fewer than half: a file that otherwise fits its volume
    far = [p for p in outside if limit is None or _past(p[5], shape)[0] > limit]
    if outside and (far or not stray):
        furthest = max(_past(p[5], shape)[0] for p in outside)
        spans = ", ".join(f"{a} {min(p[5][i] for p in at):g} to {max(p[5][i] for p in at):g}"
                          for i, a in enumerate("xyz"))
        if not stray:
            advice = ("With half of its points or more outside, the file is not in voxels of this tomogram: bind the "
                      "tomogram of the same run and voxel spacing. params.drop_outside is for a few points of a file "
                      "that otherwise fits its tomogram, not for these, and no value of it reads this file")
        else:
            advice = ("Either the points are not in voxels of this tomogram (the tomogram of another run or another "
                      "voxel spacing was bound: bind the one of the same run and spacing), or the file is of this "
                      "tomogram and these are positions a picker or a refinement put past its faces. Only in the "
                      f"last case, leave them out with params.drop_outside: {_covering(furthest):g} or more, the "
                      "distance in voxels past a face up to which a point is left out (the furthest here is "
                      f"{furthest:.3g}); {len(at) - len(outside)} points are then marked, each still with its own "
                      "number, and none is moved")
        short = stray and limit is not None             # the param is given and these points are past it
        named = far if short else outside
        which = f"{len(far)} of them further out than params.drop_outside {limit:g}: " if short else ""
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} voxels "
                         f"(x, y, z) of {volume}: {which}" + "; ".join(_shown(p, shape) for p in named[:SHOWN])
                         + (f"; ... ({len(named)} in all)" if len(named) > SHOWN else "")
                         + f". The file's locations span {spans}.{_spacings(table, voxel)} {advice}")
    gone = {p[0] for p in outside}
    kept = [p for p in at if p[0] not in gone]
    array = _Points(shape, voxel, *(np.array([p[n] for p in kept], np.int64) for n in (0, 2, 3, 4)), radius)
    array.dropped = [{"point": p[0], "line": p[1], "x": p[5][0], "y": p[5][1], "z": p[5][2],
                      "voxels_outside": _past(p[5], shape)[0]} for p in outside]
    return array
