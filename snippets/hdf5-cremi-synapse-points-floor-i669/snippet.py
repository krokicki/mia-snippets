"""A label only: the synaptic sites of one CREMI-format HDF5 file (a zip member or a plain URL), marked as points on
the grid of the file's `volumes/raw`, as `zyx` instance ids. A site is in the voxel that holds its location.

A CREMI file keeps its synapse annotations as tables, not as a volume:

    annotations/ids                         (N,)    the id of the site each row describes
    annotations/locations                   (N, 3)  the site's position: z, y, x in nm
    annotations/types                       (N,)    'presynaptic_site' or 'postsynaptic_site' (optional)
    annotations/presynaptic_site/partners   (M, 2)  one row per connection: (presynaptic id, postsynaptic id)

and the grid they are on is `volumes/raw` (stored z, y, x) with its attributes `resolution` (nm per voxel, z, y, x)
and `offset` (nm). Voxel i of an axis covers the nm from i * resolution up to (i + 1) * resolution, so a site is
marked at voxel

    floor((location + annotations.offset - volumes/raw.offset) / resolution)        per axis, z, y, x

(an offset that is not stored is 0). That is the rule SynEM-Bench (Zenodo 24526059) states for its files, "Voxel
index = floor(location / resolution)", whose locations are mostly not whole multiples of the voxel size. The voxel
holds the site's id + 1 (ids start at 0, the background of a label image) and every other voxel is 0; of several
sites in one voxel it holds the lowest id. `sites` chooses which sites are marked: `pre`, `post` or `both`. A site
whose voxel is outside the grid raises. With `radius_nm`, every voxel whose centre is within that many nm of the
centre of a site's voxel is marked too (a ball in space, whatever the voxels' proportions). `open_array` reads the
tables and the attributes, never a voxel of the volumes; `read` paints only the region it is asked for from the
sites held in memory.
"""
import math
from pathlib import Path
from typing import BinaryIO, Callable

import h5py
import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

NAME = "hdf5-cremi-synapse-points-floor-i669"
GRID = "volumes/raw"
IDS = "annotations/ids"
LOCATIONS = "annotations/locations"
TYPES = "annotations/types"
PARTNERS = "annotations/presynaptic_site/partners"
PRE, POST = "presynaptic_site", "postsynaptic_site"
SITES = {"pre": (PRE,), "post": (POST,), "both": (PRE, POST)}
DTYPES = ("uint16", "uint32", "uint64")     # the first that holds the file's largest id + 1
LISTED = 40                                 # datasets, sites or types named in an error at most
Index = int | slice


class _Sites:
    """zyx instance ids: each marked site's id + 1 at its voxel, or in a ball around it; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tables are read at open): the harness may search it whole

    def __init__(self, shape: tuple[int, int, int], resolution: tuple[float, float, float], dtype: np.dtype,
                 values: np.ndarray, voxels: np.ndarray, radius_nm: float, n_sites: int) -> None:
        """`values` ascending and `voxels` (their rows, z y x) all different: one site per voxel, the lowest id of
        those the tables put there. `n_sites` is how many ids were chosen, those that share a voxel included."""
        self.shape: tuple[int, ...] = shape
        self.voxel_size_nm: dict[str, float] | None = dict(zip("zyx", resolution))
        self.dtype: np.dtype = dtype
        self._values = values
        self._z, self._y, self._x = (voxels[:, d] for d in range(3))
        self._rz, self._ry, self._rx = resolution
        self._radius = radius_nm
        # how many voxels along each axis the ball reaches from its centre
        self._reach = tuple(int(math.floor(radius_nm / r)) for r in resolution)
        self.n_sites = n_sites              # ids chosen by `sites`
        self.n_marked = len(values)         # voxels that hold one (n_sites less the ids that share a voxel)

    def _points(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Plane k of the sites' own voxels into `out`, which is zeros and stands at row y0, column x0."""
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        at = np.flatnonzero((self._z == k) & (self._y >= y0) & (self._y < y1) & (self._x >= x0) & (self._x < x1))
        out[self._y[at] - y0, self._x[at] - x0] = self._values[at]      # no voxel twice: one site per voxel

    def _balls(self, out: np.ndarray, k: int, y0: int, x0: int) -> None:
        """Plane k of the balls into `out`, which is zeros and stands at row y0, column x0. A voxel in reach of
        several sites takes the nearest, measured in nm between voxel centres, and the lower id of two equally
        near: each voxel is decided alone, so a region reads as the same voxels of the whole array."""
        dz_reach, dy_reach, dx_reach = self._reach
        y1, x1 = y0 + out.shape[0], x0 + out.shape[1]
        near = np.flatnonzero((np.abs(self._z - k) <= dz_reach) & (self._y >= y0 - dy_reach)
                              & (self._y < y1 + dy_reach) & (self._x >= x0 - dx_reach) & (self._x < x1 + dx_reach))
        if not near.size:
            return
        limit = self._radius * self._radius
        best = np.full(out.shape, np.inf)       # squared nm from each voxel to the site it holds
        for i in near.tolist():                 # ascending ids: of two equally near, the first stays
            yc, xc = int(self._y[i]), int(self._x[i])
            depth = ((int(self._z[i]) - k) * self._rz) ** 2
            ya, yb = max(yc - dy_reach, y0), min(yc + dy_reach + 1, y1)
            xa, xb = max(xc - dx_reach, x0), min(xc + dx_reach + 1, x1)
            if ya >= yb or xa >= xb:
                continue
            yy, xx = np.ogrid[ya - yc:yb - yc, xa - xc:xb - xc]
            d = (yy * self._ry) ** 2 + (xx * self._rx) ** 2 + depth
            ys, xs = slice(ya - y0, yb - y0), slice(xa - x0, xb - x0)
            take = (d <= limit) & (d < best[ys, xs])
            best[ys, xs][take] = d[take]
            out[ys, xs][take] = self._values[i]

    def read(self, region: dict[str, Index]) -> np.ndarray:
        picks = [range(n)[region.get(a, slice(None))] for a, n in zip(self.axes, self.shape)]   # an int out of
        shape = tuple(len(p) for p in picks if isinstance(p, range))                             # range raises
        planes, rows, cols = (p if isinstance(p, range) else range(p, p + 1) for p in picks)
        out = np.zeros((len(planes), len(rows), len(cols)), self.dtype)
        if not out.size:
            return out.reshape(shape)
        paint = self._balls if self._radius > 0 else self._points
        y0, y1 = min(rows[0], rows[-1]), max(rows[0], rows[-1]) + 1
        x0, x1 = min(cols[0], cols[-1]), max(cols[0], cols[-1]) + 1
        whole = rows.step == 1 and cols.step == 1        # the region is the box itself: paint straight into it
        for n, k in enumerate(planes):
            if whole:
                paint(out[n], k, y0, x0)
            else:                                       # a stepped or reversed region: paint its box, then pick
                box = np.zeros((y1 - y0, x1 - x0), self.dtype)
                paint(box, k, y0, x0)
                out[n] = box[np.ix_(np.asarray(rows) - y0, np.asarray(cols) - x0)]
        return out.reshape(shape)


def _offers(f: h5py.File) -> str:
    """Every dataset of the file with its dtype and stored shape, as an error names them."""
    rows: list[str] = []

    def visit(name: str, obj: h5py.Group | h5py.Dataset) -> None:
        if isinstance(obj, h5py.Dataset):
            rows.append(f"{name} ({obj.dtype} {list(obj.shape)})")

    f.visititems(visit)
    more = f" and {len(rows) - LISTED} more" if len(rows) > LISTED else ""
    return f"datasets (dtype, stored shape): {', '.join(rows[:LISTED]) or 'none'}{more}"


def _dataset(f: h5py.File, key: str, kinds: str, shape: str,
             fits: Callable[[h5py.Dataset], bool] = lambda ds: True) -> h5py.Dataset:
    """The dataset at `key`, which a CREMI file must hold with a dtype kind of `kinds` and a shape that `fits`
    (`shape` says it in words)."""
    ds = f.get(key)
    if not isinstance(ds, h5py.Dataset):
        raise KeyError(f"no dataset {key!r} in the file, which {NAME} needs: it reads the synapse annotations of a "
                       f"CREMI-format HDF5 file ({IDS}, {LOCATIONS}, {PARTNERS}) on the grid of {GRID}; "
                       f"{_offers(f)}")
    if ds.dtype.kind not in kinds or not fits(ds):
        raise ValueError(f"dataset {key!r} is {ds.dtype} {list(ds.shape)}, not {shape} as in a CREMI-format file; "
                         f"{_offers(f)}")
    return ds


def _triple(attrs: h5py.AttributeManager, name: str, of: str, default: float | None) -> tuple[float, float, float]:
    """The attribute `name` as three finite numbers (z, y, x); `default` for each when it is not stored, or an
    error when there is no default."""
    if name not in attrs:
        if default is None:
            raise ValueError(f"{of} has no attribute {name!r} (its attributes: {sorted(attrs) or 'none'}): a CREMI "
                             "file states there the nm per voxel along z, y, x, and without it the annotations' "
                             "locations, which are in nm, cannot be placed on the grid")
        return (default, default, default)
    try:
        vals = [float(v) for v in np.ravel(attrs[name])]
    except (TypeError, ValueError):
        vals = []
    if len(vals) != 3 or not all(math.isfinite(v) for v in vals):
        raise ValueError(f"attribute {name!r} of {of} is {attrs[name]!r}, not three numbers (z, y, x)")
    return (vals[0], vals[1], vals[2])


def _text(value: object) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _counted(counts: dict[str, int]) -> str:
    shown = ", ".join(f"{name!r} ({count})" for name, count in sorted(counts.items())[:LISTED])
    return shown + (f", ... ({len(counts)} in all)" if len(counts) > LISTED else "") or "none"


def _tables(f: h5py.File) -> tuple[dict[int, tuple[tuple[float, float, float], str]], int]:
    """The file's sites, id -> (location as stored: z, y, x in nm; 'presynaptic_site' or 'postsynaptic_site'), and
    the number of partner rows. A site's kind is what annotations/types says of it, which must agree with the
    column of the partners table its id stands in; without a types table it is that column alone. Several rows
    with one id must say the same of it; several ids may share a location (a presynaptic site that is listed once
    per partner, under an id for each)."""
    ids_ds = _dataset(f, IDS, "iu", "a 1-D table of whole-number ids", lambda ds: ds.ndim == 1)
    n = int(ids_ds.shape[0])
    loc_ds = _dataset(f, LOCATIONS, "iuf", f"an ({n}, 3) table of numbers, one row per row of {IDS}",
                      lambda ds: tuple(ds.shape) == (n, 3))
    par_ds = _dataset(f, PARTNERS, "iu", "an (M, 2) table of whole-number ids (presynaptic id, postsynaptic id)",
                      lambda ds: ds.ndim == 2 and ds.shape[1] == 2)
    ids = [int(v) for v in np.asarray(ids_ds[()]).tolist()]
    locations = np.asarray(loc_ds[()], np.float64).reshape(n, 3)
    partners = np.asarray(par_ds[()]).reshape(-1, 2)
    pre = {int(v) for v in partners[:, 0].tolist()}
    post = {int(v) for v in partners[:, 1].tolist()}
    if not np.isfinite(locations).all():
        raise ValueError(f"{LOCATIONS} holds values that are not finite numbers "
                         f"({int((~np.isfinite(locations)).any(axis=1).sum())} of {n} rows)")

    types: list[str] | None = None
    if isinstance(f.get(TYPES), h5py.Dataset):
        types_ds = _dataset(f, TYPES, "SOU", f"a 1-D table of text, one entry per row of {IDS} ({n})",
                            lambda ds: tuple(ds.shape) == (n,))
        types = [_text(v) for v in np.asarray(types_ds[()]).tolist()]
        counts: dict[str, int] = {}
        for t in types:
            counts[t] = counts.get(t, 0) + 1
        if not set(counts) <= {PRE, POST}:
            raise ValueError(f"{TYPES} holds {_counted(counts)} (rows of each); {NAME} reads annotations of the "
                             f"types {PRE!r} and {POST!r} only and gives no other type a meaning")

    sites: dict[int, tuple[tuple[float, float, float], str]] = {}
    for k, site in enumerate(ids):
        if types is not None:
            kind = types[k]
        elif (site in pre) != (site in post):
            kind = PRE if site in pre else POST
        else:
            raise ValueError(f"id {site} ({IDS} row {k}) stands in {'both columns' if site in pre else 'no row'} of "
                             f"{PARTNERS}, and the file has no {TYPES} table: nothing says whether it is a "
                             "presynaptic or a postsynaptic site")
        z, y, x = locations[k].tolist()
        entry = ((z, y, x), kind)
        if sites.setdefault(site, entry) != entry:
            raise ValueError(f"id {site} has two rows that differ ({IDS} row {k}: location {list(entry[0])}, "
                             f"{entry[1]}; an earlier row: {list(sites[site][0])}, {sites[site][1]}): an id names "
                             "one site")
    for column, members, kind in ((0, pre, PRE), (1, post, POST)):
        missing = sorted(members - set(sites))
        if missing:
            raise ValueError(f"{PARTNERS} column {column} names {len(missing)} ids that {IDS} does not hold "
                             f"(first: {missing[:5]}): the partners table is not of these annotations")
        wrong = sorted(i for i in members if sites[i][1] != kind)
        if wrong:
            raise ValueError(f"{PARTNERS} column {column} holds the {kind}s, but {len(wrong)} of its ids are "
                             f"{sites[wrong[0]][1]}s by {TYPES} (first: {wrong[:5]}): the two tables disagree on "
                             "which site is presynaptic")
    return sites, int(partners.shape[0])


def _hdf5(file: BinaryIO | Path, url: str) -> h5py.File:
    try:
        return h5py.File(file, "r", locking=False) if isinstance(file, Path) else h5py.File(file, "r")
    except OSError as e:
        size = f" ({file.stat().st_size} bytes as fetched)" if isinstance(file, Path) else ""
        raise OSError(f"{url}{size} is not an HDF5 file that h5py can open: {e}") from e


def _radius(value: object) -> float:
    """params.radius_nm as a finite number of nm >= 0; 0 when it is not set."""
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"params.radius_nm must be a number of nm >= 0 (0, the default, marks a site's voxel "
                         f"alone), got {value!r}")
    return float(value)


def _open(f: h5py.File, url: str, choice: object, radius_nm: float) -> _Sites:
    sites, pairs = _tables(f)
    grid = _dataset(f, GRID, "biuf", "a 3-D volume stored z, y, x", lambda ds: ds.ndim == 3)
    nz, ny, nx = (int(n) for n in grid.shape)
    shape = np.array([nz, ny, nx], np.int64)
    resolution = _triple(grid.attrs, "resolution", GRID, None)
    if not all(v > 0 for v in resolution):
        raise ValueError(f"attribute 'resolution' of {GRID} is {list(resolution)}: the nm per voxel along z, y, x "
                         "must be positive")
    grid_offset = _triple(grid.attrs, "offset", GRID, 0.0)
    group_offset = _triple(f["annotations"].attrs, "offset", "the group 'annotations'", 0.0)
    stated = (f"{GRID} is {nz} x {ny} x {nx} voxels (z, y, x) of {list(resolution)} nm, offset {list(grid_offset)} "
              f"nm; the annotations' offset is {list(group_offset)} nm")

    n_pre = sum(1 for _, kind in sites.values() if kind == PRE)
    holds = (f"the file holds {n_pre} presynaptic sites and {len(sites) - n_pre} postsynaptic sites (ids), joined "
             f"by {pairs} rows of {PARTNERS}")
    if not isinstance(choice, str) or choice not in SITES:
        raise ValueError(f"params.sites must be 'pre' (the presynaptic sites), 'post' (the postsynaptic sites) or "
                         f"'both', got {choice!r}; {holds}")
    if not sites:
        raise ValueError(f"{url}: {IDS} is empty, the file annotates no synaptic site")
    if min(sites) < 0 or max(sites) + 1 > np.iinfo(np.uint64).max:
        raise ValueError(f"the ids of {IDS} run from {min(sites)} to {max(sites)}; a voxel holds id + 1, which must "
                         "be 1..18446744073709551615")
    # the same for every choice of `sites`: by all the ids of the file
    dtype = np.dtype(next(name for name in DTYPES if max(sites) + 1 <= np.iinfo(name).max))
    chosen = sorted(i for i, (_, kind) in sites.items() if kind in SITES[choice])
    if not chosen:
        raise ValueError(f"params.sites {choice!r} chooses no site: {holds}")
    position = (np.array([sites[i][0] for i in chosen], np.float64) + np.array(group_offset)
                - np.array(grid_offset))
    # the stated rule as numpy evaluates it, the quotient in float64 and then floor (not floor_divide, which puts a
    # location of 6.0 nm on voxels of 0.1 nm at 59: 0.1 as stored is a little more than a tenth)
    index = np.floor(position / np.array(resolution))
    outside = np.flatnonzero(((index < 0) | (index >= shape)).any(axis=1))
    if outside.size:
        k = int(outside[0])
        raise ValueError(f"{outside.size} of the {len(chosen)} chosen sites lie outside the grid: id {chosen[k]} at "
                         f"{list(sites[chosen[k]][0])} nm is voxel {[int(v) for v in index[k].tolist()]} (z, y, x). "
                         f"{stated}. A site is marked at floor((location + annotations offset - volume offset) / "
                         "resolution), the locations read as z, y, x in nm; annotations that do not fit are not of "
                         "this volume, or are stored in another order or unit, which this snippet does not read")
    voxels = index.astype(np.int64)
    # `chosen` ascends, so the first site of each voxel is its lowest id: the one the voxel holds
    _, first = np.unique(voxels, axis=0, return_index=True)
    first.sort()
    values = np.array([chosen[k] + 1 for k in first.tolist()], dtype)
    return _Sites((nz, ny, nx), resolution, dtype, values, voxels[first], radius_nm, len(chosen))


def open_array(src: Source, io: IO) -> Array:
    if len(src.urls) != 1:
        raise ValueError(f"{NAME} reads the annotations of one CREMI HDF5 file, got {len(src.urls)} urls; bind "
                         "each file as its own label, paired with that file's volumes/raw")
    radius_nm = _radius(src.params.get("radius_nm"))
    url = src.urls[0]
    try:
        fh: BinaryIO = io.open(url)
        f = _hdf5(fh, url)
    except NeedsFetch:      # a deflated zip member, or a server without Range: stage the whole file
        path: Path = io.fetch(url)
        f = _hdf5(path, url)
    try:
        return _open(f, url, src.params.get("sites"), radius_nm)
    finally:
        f.close()           # everything read is in memory: no handle outlives the open
