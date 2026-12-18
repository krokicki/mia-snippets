"""A label only: the points of one CryoET Data Portal points file (`*_point.ndjson`, `*_orientedpoint.ndjson`: one
JSON object per line, `{"type": "point", "location": {"x": .., "y": .., "z": ..}}`, in voxels of a tomogram) marked
on the grid of one level of that tomogram's OME-Zarr v2 image, as `zyx` instance ids.

`urls` are two, in either order: the points file and the level array of the tomogram the points were placed on
(`<store>.zarr/0` or `<store>.zarr/0/.zarray`). The level is the url that has a `.zarray`. Of the tomogram only
that `.zarray` (the shape) and the group's `.zattrs` (the `multiscales`: axes and each level's scale) are read;
never a chunk. `open_array` reads those two documents and the whole points file (text, about 100 bytes a point) and
checks every line. A point marks one voxel with its 1-based number in the file, every other voxel is 0:

    plane  z = floor(location.z * f)     voxel i covers [i, i + 1) on every axis
    row    y = floor(location.y * f)     f = the first level's scale / the bound level's scale on that axis:
    column x = floor(location.x * f)     1 on the full resolution level, whose voxels the locations are in

With `radius`, every voxel within that many voxels of a point's voxel is marked too (a ball). `read` paints only
the region it is asked for; nothing is kept between reads.
"""
import json
import math

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TYPES = ("orientedPoint", "point")      # the portal's point shapes that are a location and nothing this label needs
STORED_AXES = "tczyx"                   # the axis names an OME-Zarr image may have
NM_PER_UNIT = {"angstrom": 0.1, "nanometer": 1.0, "micrometer": 1e3, "millimeter": 1e6, "centimeter": 1e7,
               "meter": 1e9}            # NGFF (UDUNITS-2) names of the length units read
POINTS_MAX = 256 << 20                  # a points file is about 100 bytes a point; more than this is not one
META_MAX = 16 << 20                     # .zarray and .zattrs are a few kB
SHOWN = 20                              # entries listed in an error at most
Index = int | slice


def _head(io: IO, url: str, n: int) -> bytes:
    """The first n bytes of a file (fewer when it is shorter)."""
    try:
        with io.open(url) as f:
            return f.read(n)
    except NeedsFetch:          # a server without Range: stage the whole file
        with open(io.fetch(url), "rb") as f:
            return f.read(n)


def _document(io: IO, url: str) -> dict | None:
    """The JSON object at `url`; None when nothing is there (HTTP 404, or 403 as a bucket that may not be listed
    answers for a missing key; offline, a url the cache does not hold) or what is there is not a JSON object."""
    try:
        data = _head(io, url, META_MAX + 1)
    except FileNotFoundError:
        return None
    except Exception as e:      # io raises its HTTP client's status error
        if getattr(getattr(e, "response", None), "status_code", None) in (403, 404):
            return None
        raise
    try:
        doc = json.loads(data)
    except ValueError:          # not JSON, not UTF-8, or cut at META_MAX
        return None
    return doc if isinstance(doc, dict) else None


def _array_url(url: str) -> str:
    """The array directory's url without a trailing slash, from the directory url or its `.zarray` url."""
    url = url.rstrip("/")
    return url[:-len("/.zarray")] if url.endswith("/.zarray") else url


def _levels(doc: dict | None) -> list[tuple[dict, dict]]:
    """(multiscale, dataset) of every level a group's `.zattrs` names, in its order."""
    multiscales = doc.get("multiscales") if doc else None
    return [(ms, ds) for ms in (multiscales if isinstance(multiscales, list) else []) if isinstance(ms, dict)
            for ds in (ms.get("datasets") if isinstance(ms.get("datasets"), list) else []) if isinstance(ds, dict)]


def _offer(group: str, levels: list[tuple[dict, dict]]) -> str:
    """The level urls a group offers, for an error."""
    return ", ".join(f"{group}/{str(ds.get('path')).strip('/')}" for _, ds in levels[:SHOWN]) or "none"


def _scale(axes: str, ms: dict, ds: dict) -> list[float] | None:
    """A level's `scale` per stored axis (times the multiscale's own, when it has one); None when it has none or
    one that is not a positive number per axis."""
    scale, found = [1.0] * len(axes), False
    for listed in (ds.get("coordinateTransformations"), ms.get("coordinateTransformations")):
        for tr in listed if isinstance(listed, list) else []:
            if isinstance(tr, dict) and tr.get("type") == "scale":
                s = tr.get("scale")
                if (not isinstance(s, list) or len(s) != len(axes)
                        or not all(_number(v) and v > 0 for v in s)):
                    return None
                scale, found = [a * float(b) for a, b in zip(scale, s)], True
    return scale if found else None


class _Grid:
    """What the tomogram's level says: its zyx shape, its voxel size, and how many of its voxels one voxel of the
    image's first level is, per axis (the points are in voxels of the first)."""

    def __init__(self, io: IO, url: str, meta: dict) -> None:
        self.url = url
        if meta.get("zarr_format") != 2:
            raise ValueError(f"{url}/.zarray: zarr_format {meta.get('zarr_format')!r}, this snippet reads the grid "
                             "of a Zarr v2 array")
        shape = meta.get("shape")
        if (not isinstance(shape, list) or not shape
                or not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in shape)):
            raise ValueError(f"{url}/.zarray: shape {shape!r} is not a list of sizes > 0")
        group, _, path = url.rpartition("/")
        levels = _levels(_document(io, f"{group}/.zattrs"))
        at = [i for i, (_, ds) in enumerate(levels) if str(ds.get("path")).strip("/") == path]
        if not at:
            raise ValueError(f"{group}/.zattrs has no multiscales dataset with path {path!r}: the tomogram url must "
                             "be a level array directly inside an OME-Zarr v2 image group, whose multiscales give "
                             f"the axes and the voxel size; that group names the levels: {_offer(group, levels)}")
        ms, ds = levels[at[0]]
        first = next(d for m, d in levels if m is ms)       # the multiscale's first dataset: its full resolution
        axes, units = _axes(ms.get("axes"), len(shape), group)
        if not {"z", "y", "x"} <= set(axes):
            raise ValueError(f"{url} has the axes {axes} {shape}: a points file gives x, y and z, so the tomogram "
                             "must have a z, a y and an x axis")
        if "t" in axes and shape[axes.index("t")] != 1:
            raise ValueError(f"{url} has {shape[axes.index('t')]} timepoints ({axes} {shape}); a points file names "
                             "none, so it is not marked on a time series")
        self.shape: tuple[int, int, int] = tuple(shape[axes.index(a)] for a in "zyx")
        scale = _scale(axes, ms, ds)
        voxel = {a: scale[axes.index(a)] * NM_PER_UNIT.get(str(units[axes.index(a)]), 0.0) for a in "zyx"} \
            if scale else None
        self.voxel_nm: dict[str, float] | None = voxel if voxel and all(v > 0 for v in voxel.values()) else None
        self.factor: tuple[float, float, float] = (1.0, 1.0, 1.0)
        if ds is not first:
            full = _scale(axes, ms, first)
            if scale is None or full is None:
                raise ValueError(f"{url} is not the first level of its image and {group}/.zattrs gives no scale "
                                 "for it or for the first, so the points, which are in voxels of the first level, "
                                 f"cannot be placed on it; bind {group}/{str(first.get('path')).strip('/')}")
            self.factor = tuple(full[axes.index(a)] / scale[axes.index(a)] for a in "zyx")


def _axes(listed: object, rank: int, group: str) -> tuple[str, list[str | None]]:
    """Axis letters in storage order and each axis's unit, from a multiscale's `axes` (NGFF 0.4 objects, 0.3
    names; before 0.3 there is none and an image is tczyx)."""
    if listed is None and rank == 5:
        return STORED_AXES, [None] * 5
    items = listed if isinstance(listed, list) else []
    names = [str(a.get("name") if isinstance(a, dict) else a).lower() for a in items]
    units = [a.get("unit") if isinstance(a, dict) else None for a in items]
    if (len(names) != rank or any(n not in tuple(STORED_AXES) for n in names) or len(set(names)) != rank
            or not {"y", "x"} <= set(names)):
        raise ValueError(f"{group}/.zattrs multiscales axes {listed!r} are not {rank} distinct axes named "
                         f"t, c, z, y, x with y and x among them")
    return "".join(names), units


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


class _Points:
    """zyx instance ids: point k of the file (from 1) at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the points are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], voxel: dict[str, float] | None, z: np.ndarray, y: np.ndarray,
                 x: np.ndarray, radius: int) -> None:
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = voxel     # the level's: the label is on its grid
        self.dtype: np.dtype = np.dtype("uint16" if len(z) <= 65535 else "uint32")
        self._z, self._y, self._x, self._radius = z, y, x, radius
        self.n_points = len(z)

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
            out[ys, xs][take] = i + 1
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


def _sort(io: IO, urls: tuple[str, ...]) -> tuple[str, str, dict]:
    """(points file url, level array url, the level's `.zarray`) of the two urls. The level is the one that has a
    `.zarray`: the url that names it, or else the one with a `.zarray` under it."""
    arrays = [_array_url(u) for u in urls]
    named = [i for i, u in enumerate(urls) if u.rstrip("/").endswith("/.zarray")]
    found = {i: _document(io, f"{arrays[i]}/.zarray") for i in (named if len(named) == 1 else range(len(urls)))}
    grids = [i for i, doc in found.items() if doc is not None]
    if len(grids) == 1:
        return urls[1 - grids[0]], arrays[grids[0]], found[grids[0]]
    if grids:
        raise ValueError("both urls are Zarr arrays (each has a .zarray); one must be the points file (.ndjson) "
                         f"and the other the level array of the tomogram its points are on: {', '.join(urls)}")
    # neither is an array: say what a url that is an image group offers
    offers = [f"{a} is an OME-Zarr image group, not one of its levels: bind one of {_offer(a, levels)} (the points "
              "are in voxels of the first)" for a in arrays for levels in [_levels(_document(io, f"{a}/.zattrs"))]
              if levels]
    raise ValueError("neither url has a .zarray: one must be the level array of the OME-Zarr v2 tomogram the points "
                     "are on (<store>.zarr/0 or <store>.zarr/0/.zarray) and the other the points file (.ndjson), "
                     f"got {', '.join(urls)}" + "".join(f"; {o}" for o in offers))


def open_array(src: Source, io: IO) -> Array:
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, int) or radius < 0:
        raise ValueError(f"params.radius must be a whole number of voxels >= 0, got {radius!r}")
    if len(src.urls) != 2:
        raise ValueError("this snippet reads two urls, the points file (.ndjson) and the level array of the "
                         f"OME-Zarr v2 tomogram whose voxels its points are in (<store>.zarr/0), got {len(src.urls)}")
    table, volume, meta = _sort(io, tuple(src.urls))
    grid = _Grid(io, volume, meta)
    (nz, ny, nx), (fz, fy, fx) = grid.shape, grid.factor
    points = _locations(_head(io, table, POINTS_MAX + 1), table)
    # The voxel a location lies in, voxel i covering [i, i + 1) on every axis: a whole number is a face between
    # two voxels, not a voxel's centre. The files in front of this snippet show it (README): the centre of the
    # particle a point names is at index location - 0.5 in y and x. A level made of blocks of the first level's
    # voxels keeps the same origin, so its voxel is the location times the ratio of the two scales, floored.
    at = [(line, math.floor(pz * fz), math.floor(py * fy), math.floor(px * fx), (px, py, pz))
          for line, px, py, pz in points]
    outside = [p for p in at if not (0 <= p[1] < nz and 0 <= p[2] < ny and 0 <= p[3] < nx)]
    if outside:
        line, _, _, _, (px, py, pz) = outside[0]
        spans = ", ".join(f"{a} {min(p[4][i] for p in at):g} to {max(p[4][i] for p in at):g}"
                          for i, a in enumerate("xyz"))
        scaled = "" if grid.factor == (1.0, 1.0, 1.0) else \
            f" (a level whose voxels are {1 / fx:g} x {1 / fy:g} x {1 / fz:g} voxels of the first level)"
        raise ValueError(f"{table}: {len(outside)} of its {len(at)} points lie outside the {nx} x {ny} x {nz} "
                         f"voxels (x, y, z) of {volume}{scaled}, the first on line {line}: x {px:g}, y {py:g}, "
                         f"z {pz:g}; the file's locations span {spans}. The points are not in voxels of this "
                         "tomogram: bind the tomogram of the same run and voxel spacing")
    return _Points((nz, ny, nx), grid.voxel_nm, np.array([p[1] for p in at], np.int64),
                   np.array([p[2] for p in at], np.int64), np.array([p[3] for p in at], np.int64), radius)
