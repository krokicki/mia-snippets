"""A label only: the points of one CryoET Data Portal instance-points file (`*_instancesegmentation.ndjson`: one
JSON object per line, `{"type": "instancePoint", "location": {"x": .., "y": .., "z": ..}, "instance_id": ..}`, in
voxels of a tomogram) marked on the grid of that tomogram's MRC volume, as `zyx` instance ids.

`urls` are two files, in either order, told apart by their first bytes: the points file and the MRC tomogram the
points were placed on. Of the MRC only the 1024-byte header is read, for the grid and the voxel size; never a
voxel. `open_array` reads that header and the whole points file (text, about 130 bytes a point) and checks every
line. A point marks one voxel, every other voxel is 0:

    value    = instance_id + 1      the file's ids count from 0, which is the label's background
    plane  z = floor(location.z)    the voxel the location lies in, voxel i covering [i, i + 1)
    row    y = floor(location.y)    counted from the first row the MRC stores, as mrc-http-3 returns it
    column x = floor(location.x)

Lines that share an `instance_id` are points of one instance and hold one value. With `radius`, every voxel within
that many voxels of a point's voxel is marked too (a ball). `read` paints only the region it is asked for; nothing
is kept between reads.
"""
import json
import math
import struct

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TYPE = "instancePoint"                  # the portal's point shape that carries an instance_id
MRC_MODES = (0, 1, 2, 6, 12)            # the modes mrc-http-3 reads: this label pairs with what it opens
POINTS_MAX = 256 << 20                  # a points file is about 130 bytes a point; more than this is not one
ID_MAX = 2 ** 32 - 2                    # instance_id + 1 has to fit uint32
RADIUS_MAX = 512                        # voxels; a larger ball is a mistake in the binding, not a mark
SHOWN = 20                              # entries listed in an error at most
Index = int | slice
Point = tuple[int, int, float, float, float]    # line number, instance_id, x, y, z


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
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
        raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header; one of the two urls must be the "
                         "MRC tomogram the points are on and the other the points file (.ndjson)")
    order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
    nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
    mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
    maps = struct.unpack_from(order + "3i", h, 64)
    if mode not in MRC_MODES or min(nx, ny, nz) < 1:
        raise ValueError(f"{url}: not an MRC header this snippet reads (n = {nx, ny, nz}, mode {mode}); one of "
                         "the two urls must be the MRC tomogram the points are on and the other the points file")
    if maps != (1, 2, 3):
        raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
    # cell is in Å over m samples (MRC2014); fall back to n when m is unset
    n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
    voxel = {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None
    return (nz, ny, nx), voxel


def _number(v: object) -> bool:
    """A finite JSON number (not true or false) that a float holds."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return abs(v) < 2 ** 53 if isinstance(v, int) else math.isfinite(v)


def _instance(v: object) -> int | None:
    """An instance_id as a whole number from 0, or None when it is not one (3.0 is 3; true and "3" are not)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= ID_MAX or v != int(v):
        return None
    return int(v)


def _points(data: bytes, url: str) -> list[Point]:
    """(line number, instance_id, x, y, z) of every instancePoint, in file order; blank lines are no points."""
    if len(data) > POINTS_MAX:
        raise ValueError(f"{url}: more than {POINTS_MAX} bytes, not a points file")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{url}: not text: starts {data[:16]!r}; this snippet reads a CryoET Data Portal "
                         "instance-points file, one JSON object per line") from None
    points: list[Point] = []
    other: dict[str, int] = {}          # types this snippet does not read -> lines
    for line, row in enumerate(text.split("\n"), 1):
        if not row.strip():
            continue
        try:
            obj = json.loads(row)
        except ValueError:
            raise ValueError(f"{url} line {line}: not JSON: {row[:80]!r}; this snippet reads a points file with "
                             "one JSON object per line (.ndjson)") from None
        kind = obj.get("type") if isinstance(obj, dict) else None
        if kind != TYPE:
            other[repr(kind)[:60]] = other.get(repr(kind)[:60], 0) + 1
            continue
        at = obj.get("location")
        xyz = [at.get(a) for a in "xyz"] if isinstance(at, dict) else []
        if len(xyz) != 3 or not all(_number(v) for v in xyz):
            raise ValueError(f"{url} line {line}: the {TYPE} has no location with finite numbers x, y and z: "
                             f"{row[:120]!r}")
        instance = _instance(obj.get("instance_id"))
        if instance is None:
            raise ValueError(f"{url} line {line}: the {TYPE} has no instance_id that is a whole number from 0 to "
                             f"{ID_MAX} (the label holds instance_id + 1); its keys are "
                             f"{sorted(map(str, obj))[:SHOWN]}: {row[:160]!r}")
        points.append((line, instance, float(xyz[0]), float(xyz[1]), float(xyz[2])))
    if other:
        found = ", ".join(f"{k} ({n} lines)" for k, n in list(other.items())[:SHOWN])
        raise ValueError(f"{url}: {sum(other.values())} of its lines are not points this snippet reads, a JSON "
                         f"object whose \"type\" is {TYPE!r} with a \"location\" and an \"instance_id\"; the file "
                         f"has type {found}" + (f" and {len(points)} lines of {TYPE!r}" if points else ""))
    return points


class _Instances:
    """zyx instance ids: each point's instance_id + 1 at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the points are read at open): the harness may search it

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, z: np.ndarray, y: np.ndarray,
                 x: np.ndarray, value: np.ndarray, radius: int) -> None:
        """`z`, `y`, `x`, `value` of the points, ordered by value: where two meet, the lower is painted first."""
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the tomogram's: the points are in its voxels
        self.dtype: np.dtype = np.dtype("uint16" if not len(value) or int(value.max()) <= 65535 else "uint32")
        self._z, self._y, self._x, self._value, self._radius = z, y, x, value, radius
        self.n_points: int = len(z)
        self.n_instances: int = len(np.unique(value))

    def _paint(self, k: int, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
        """Rows y0..y1 and columns x0..x1 (ends excluded) of plane k. A voxel in reach of several points takes the
        nearest, measured between voxels, and the lower value of two equally near: each voxel is decided alone, so
        a region reads as the same voxels of the whole array."""
        out = np.zeros((y1 - y0, x1 - x0), self.dtype)
        r = self._radius
        near = np.flatnonzero((np.abs(self._z - k) <= r) & (self._y >= y0 - r) & (self._y < y1 + r)
                              & (self._x >= x0 - r) & (self._x < x1 + r))
        if not near.size or not out.size:
            return out
        best = np.full(out.shape, np.iinfo(np.int64).max, np.int64)     # squared distance to the voxel's point
        for i in near.tolist():                                          # ordered by value: the lower one first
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
            out[ys, xs][take] = self._value[i]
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
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a whole number of voxels from 0 to {RADIUS_MAX}, got {radius!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the instance-points file (.ndjson) and the MRC tomogram "
                         f"whose voxels its points are in, got {len(src.urls)}")
    heads = [(url, _head(io, url, 1024)) for url in src.urls]
    tables = [url for url, h in heads if _is_points(h)]
    volumes = [(url, h) for url, h in heads if not _is_points(h)]
    if len(tables) != 1:
        raise ValueError(f"{len(tables)} of the two urls start as a points file (text, a JSON object per line); "
                         "exactly one must, and the other must be the MRC tomogram the points are on: "
                         + ", ".join(f"{url} starts {h[:8]!r}" for url, h in heads))
    table, (volume, header) = tables[0], volumes[0]
    (nz, ny, nx), voxel = _grid(header, volume)
    points = _points(_head(io, table, POINTS_MAX + 1), table)
    # The voxel a location lies in, voxel i covering [i, i + 1) on every axis: where the portal's viewer draws it.
    # The file does not say whether a whole number is a voxel's corner or its centre; README, known limits.
    at = [(instance, line, math.floor(pz), math.floor(py), math.floor(px), (px, py, pz))
          for line, instance, px, py, pz in points]
    outside = [p for p in at if not (0 <= p[2] < nz and 0 <= p[3] < ny and 0 <= p[4] < nx)]
    if outside:
        _, line, _, _, _, (px, py, pz) = outside[0]
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}, the first on line {line}: x {px:g}, y {py:g}, z {pz:g}; "
                         "the points are not in voxels of this tomogram (bind the tomogram of the same run and "
                         "voxel spacing)")
    at.sort(key=lambda p: p[:2])        # by instance_id, then line: what is painted does not depend on file order
    return _Instances((nz, ny, nx), voxel, np.array([p[2] for p in at], np.int64),
                      np.array([p[3] for p in at], np.int64), np.array([p[4] for p in at], np.int64),
                      np.array([p[0] + 1 for p in at], np.int64), radius)
