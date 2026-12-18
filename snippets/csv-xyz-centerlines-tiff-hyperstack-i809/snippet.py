"""A label only: the 3D+t flagellum centerlines of the 3D-SpermFlagella deposit (Zenodo 15299846), one timepoint
of them drawn as `zyx` instance ids on the grid of the ImageJ hyperstack (TZYX) they were traced in.

A cell is a folder of four headerless text tables, `traces_voxels/<condition and date>/<recording>[_cell-<k>]/`:

    X.csv, Y.csv, Z.csv     one line per point along the centerline, one field per annotated timepoint, separated
                            by spaces; `NaN` after the last point of a timepoint (centerlines differ in length)
    initial_tp.csv          one whole number: the frame of the hyperstack that the first field belongs to

`urls`, in any order: the X.csv, Y.csv and Z.csv of one or more cells of one recording (plain urls, zip members,
or globs over a zip's members; `initial_tp.csv` is read from beside each X.csv whether it is listed or not) and
exactly one TIFF, the recording's hyperstack, read for its grid only (never a pixel).

The numbers index the hyperstack as it is stored, counted from 0: **X is the column, Y the row, Z the plane, and
field j is frame `initial_tp + j`**. A whole number is a voxel centre, so a point marks the voxel
floor((Z, Y, X) + 0.5). `params.t` is the frame, the same `t` the raw is read at. Each cell that has a centerline
at that frame is drawn as the straight lines through its points, in the order of the lines of the tables: one
voxel per step along the axis on which two successive points lie furthest apart, so a line is one voxel thin and
its voxels touch at a face, an edge or a corner. A voxel holds the number of its cell, 1 for the first folder in
the order of the urls sorted by name, 2 for the second, ...; every other voxel is 0. With `radius` the voxels of
the same plane within that many pixels of a line voxel hold the id too.
"""
import math
from typing import BinaryIO, Callable, TypeVar

import numpy as np
import tifffile

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

TIFF_MAGIC = (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")    # TIFF and BigTIFF, little and big endian
TABLES = ("X.csv", "Y.csv", "Z.csv")    # the three coordinate tables of a cell, by the name of the file
FIRST = "initial_tp.csv"                # the frame of a cell's first field, beside its tables
TEXT_MAX = 16 << 20                     # the longest table of the deposit is under 1 MB
RADIUS_MAX = 32.0                       # pixels; a flagellum is a few pixels wide
SHOWN = 20                              # entries listed in an error at most
OUTSIDE = {
    "refuse": "a centerline with a voxel outside the grid is not read (default)",
    "drop": "the voxels of a centerline that lie outside the grid are left out, the others are drawn",
}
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


def _some(items: list[str]) -> str:
    return "; ".join(items[:SHOWN]) + (f"; ... ({len(items)} in all)" if len(items) > SHOWN else "")


def _split(url: str) -> tuple[str, str]:
    """(the url of the folder, the name of the file in it); a zip member's folder is inside the zip."""
    member = url.rpartition("::")[2]
    name = member.rpartition("/")[2]
    return url[:len(url) - len(name)], name


def _text(io: IO, url: str) -> str:
    data = _from(io, url, lambda f: f.read(TEXT_MAX + 1))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = None
    if text is None or "\0" in text or len(data) > TEXT_MAX:
        raise ValueError(f"{url}: not a text table of at most {TEXT_MAX >> 20} MiB (it starts {data[:16]!r})")
    return text


def _table(text: str, url: str) -> np.ndarray:
    """(points, timepoints) float64 of one coordinate table; NaN where a centerline has no such point."""
    rows = [line.replace(",", " ").split() for line in text.splitlines()]
    while rows and not rows[-1]:
        rows.pop()
    if not rows:
        raise ValueError(f"{url}: an empty table")
    for n, row in enumerate(rows, 1):
        if len(row) != len(rows[0]) or not row:
            raise ValueError(f"{url}: line {n} has {len(row)} fields and line 1 has {len(rows[0])}; a table is "
                             "one line per point of the centerline with one field per timepoint")
    try:
        table = np.array(rows, dtype=np.float64)
    except ValueError:
        table = None
    if table is None or np.isinf(table).any():
        raise ValueError(f"{url}: not a table of numbers (NaN where a centerline has ended); line 1 starts "
                         f"{' '.join(rows[0][:4])!r}")
    return table


def _first(text: str, url: str) -> int:
    """The whole number an initial_tp.csv holds."""
    words = text.split()
    try:
        value = float(words[0]) if len(words) == 1 else None
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value != int(value) or value < 0:
        raise ValueError(f"{url}: holds {text[:40]!r}, not one whole number from 0, the frame of the hyperstack "
                         "that the first field of X.csv, Y.csv and Z.csv belongs to")
    return int(value)


def _grid(f: BinaryIO, url: str) -> tuple[int, int, int, int]:
    """(frames, planes, rows, columns) of a TIFF whose first series is a hyperstack TZYX."""
    with tifffile.TiffFile(f) as tif:
        series = tif.series[0]
        kept = [(a, int(n)) for a, n in zip(series.axes, series.shape) if n > 1 or a in "YX"]
        if "".join(a for a, _ in kept) != "TZYX":
            raise ValueError(f"{url}: tifffile reads its first series as axes {series.axes!r} of shape "
                             f"{tuple(series.shape)}; the centerlines are drawn on one timepoint of a hyperstack "
                             "of frames, planes, rows and columns with one sample each (TZYX), which this is not")
        tag = series.keyframe.tags.get("Orientation")
        if tag is not None and tag.value != 1:
            raise ValueError(f"{url}: its Orientation tag is {int(tag.value)}, so its rows or columns are not "
                             "stored from the top left; the coordinates index the stored array, and a reader of "
                             "the raw may turn the picture round. Not read")
        return kept[0][1], kept[1][1], kept[2][1], kept[3][1]


def _line(points: np.ndarray) -> np.ndarray:
    """The voxels (m, 3) of the straight lines through successive points (n, 3), the points' own included: one
    per step along the axis on which two points lie furthest apart, each at floor(position + 0.5)."""
    a, delta = points[:-1], np.diff(points, axis=0)
    steps = np.maximum(np.ceil(np.abs(delta).max(axis=1, initial=0)), 1).astype(np.int64)
    seg = np.repeat(np.arange(len(a)), steps)
    k = np.arange(seg.size) - np.repeat(np.cumsum(steps) - steps, steps)        # 0 .. steps - 1 of each segment
    along = np.concatenate([a[seg] + delta[seg] * (k / steps[seg])[:, None], points[-1:]])
    return np.floor(along + 0.5).astype(np.int64)


def _disc(radius: float) -> np.ndarray:
    """The (0, dy, dx) of the pixels whose centre is within radius of a pixel's own, itself included."""
    r = int(math.floor(radius))
    dy, dx = np.mgrid[-r:r + 1, -r:r + 1]
    near = dy * dy + dx * dx <= radius * radius
    return np.stack([np.zeros(int(near.sum()), np.int64), dy[near], dx[near]], axis=1)


class _Centerlines:
    """zyx instance ids: each cell's id at the voxels of its centerline; every other voxel 0."""
    axes: str = "zyx"
    access: str = "plane"       # a plane costs no bytes (the tables are read at open): the harness may search it
    voxel_size_nm: dict[str, float] | None = None   # voxel tables state no unit; a voxel's size is the raw's to say
    dtype: np.dtype = np.dtype("uint16")

    def __init__(self, shape: tuple[int, int, int], ids: np.ndarray, zyx: np.ndarray) -> None:
        self.shape: tuple[int, ...] = shape
        # one entry per marked voxel: where two cells meet, the lower id keeps the voxel
        flat = np.ravel_multi_index((zyx[:, 0], zyx[:, 1], zyx[:, 2]), shape)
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


def open_array(src: Source, io: IO) -> Array:
    t = src.params.get("t")
    if t is not None and (isinstance(t, bool) or not isinstance(t, int)):
        raise ValueError(f"params.t must be a whole number, the frame of the hyperstack, got {t!r}")
    radius = src.params.get("radius", 0)
    if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not 0 <= radius <= RADIUS_MAX:
        raise ValueError(f"params.radius must be a number of pixels from 0 to {RADIUS_MAX:g}, got {radius!r}: 0 "
                         "(default) draws a centerline one voxel thin; above 0, the voxels of the same plane "
                         "whose centre is within that many pixels of a line voxel are marked too")
    outside = src.params.get("outside", "refuse")
    if not isinstance(outside, str) or outside not in OUTSIDE:
        raise ValueError(f"params.outside must be one of {sorted(OUTSIDE)}, got {outside!r}: "
                         + "; ".join(f"{name}: {what}" for name, what in OUTSIDE.items()))

    cells: dict[str, dict[str, str]] = {}       # folder url -> file name -> url
    tiffs, said = [], []
    for url in (u for given in src.urls for u in io.expand(given)):
        folder, name = _split(url)
        if name in TABLES or name == FIRST:
            cells.setdefault(folder, {})[name] = url
        elif _from(io, url, lambda f: f.read(4)) in TIFF_MAGIC:
            tiffs.append(url)
            said.append(f"{url}: a TIFF")
        else:
            said.append(f"{url}: neither a TIFF nor a file named {', '.join(TABLES)} or {FIRST}")
    short = [f"{folder} has {', '.join(sorted(files)) or 'none'}" for folder, files in sorted(cells.items())
             if not set(TABLES) <= set(files)]
    if len(tiffs) != 1 or len(said) != 1 or not cells or short:
        raise ValueError(
            "the urls must be exactly one TIFF, the hyperstack the cells were traced in, and the X.csv, Y.csv and "
            f"Z.csv of each cell's folder ({FIRST} is read from beside them, listed or not), in any order; got "
            f"{len(tiffs)} TIFF(s) and {len(cells)} folder(s). " + _some(said + [f"{len(files)} table(s) in {folder}"
                                                                                for folder, files in sorted(cells.items())])
            + (". Folders without all three tables: " + _some(short) if short else ""))
    tiff = tiffs[0]
    frames, nz, ny, nx = _from(io, tiff, lambda f: _grid(f, tiff))
    shape = np.array([nz, ny, nx])

    loaded = []         # of each cell, in the order of its folder's url: (name, first frame, (points, timepoints, zyx))
    for folder, files in sorted(cells.items()):
        name = folder.rstrip("/").rpartition("/")[2].rpartition("::")[2] or folder
        x, y, z = (_table(_text(io, files[k]), files[k]) for k in TABLES)
        if not x.shape == y.shape == z.shape:
            raise ValueError(f"{folder}: X.csv is {x.shape[0]} lines x {x.shape[1]} fields, Y.csv {y.shape[0]} x "
                             f"{y.shape[1]} and Z.csv {z.shape[0]} x {z.shape[1]}; the three tables of a cell "
                             "have one line per point and one field per timepoint, alike")
        if not (np.array_equal(np.isnan(x), np.isnan(y)) and np.array_equal(np.isnan(x), np.isnan(z))):
            raise ValueError(f"{folder}: X.csv, Y.csv and Z.csv do not have their NaN in the same places, so a "
                             "point of a centerline lacks a coordinate")
        url = files.get(FIRST, folder + FIRST)
        try:
            first = _first(_text(io, url), url)
        except (KeyError, FileNotFoundError) as error:
            raise ValueError(f"{folder}: no {FIRST} beside X.csv ({error}); it holds the frame of the hyperstack "
                             "that the first field of the tables belongs to, and the fields cannot be placed in "
                             "time without it") from error
        if first + x.shape[1] > frames:
            raise ValueError(f"{folder}: its tables have {x.shape[1]} timepoints from frame {first} ({FIRST}), "
                             f"frames {first} to {first + x.shape[1] - 1}, and {tiff} has {frames} frames (0 to "
                             f"{frames - 1}): the cell was not traced in this hyperstack")
        loaded.append((name, first, np.stack([z, y, x], axis=2)))
    spans = _some([f"{name} (id {number}): frames {first} to {first + table.shape[1] - 1}"
                   for number, (name, first, table) in enumerate(loaded, 1)])
    if t is None or not 0 <= t < frames or not any(first <= t < first + table.shape[1] for _, first, table in loaded):
        raise ValueError(
            f"params.t {'is required' if t is None else f'{t} has no centerline'}: t is the frame of the "
            f"hyperstack (0 to {frames - 1} in {tiff}), the same t the raw is read at, and a cell is drawn at the "
            f"frames it was traced in. The cells of the urls: {spans}")

    ids, voxels = [], []
    disc = _disc(float(radius))
    for number, (name, first, table) in enumerate(loaded, 1):
        if not first <= t < first + table.shape[1]:
            continue                                    # this cell was not traced at frame t; another was
        column = table[:, t - first]                    # (points, zyx)
        there = ~np.isnan(column[:, 0])
        count = int(there.sum())
        if count == 0 or not there[:count].all():
            raise ValueError(f"{name}: field {t - first} (frame {t}) of its tables has {count} point(s) on "
                             f"{len(column)} lines" + (", with NaN before the last of them: a centerline is the "
                                                       "points of the first lines, without a gap" if count else
                                                       ": there is no centerline to draw at this frame"))
        marked = _line(column[:count])
        out = ((marked < 0) | (marked >= shape)).any(axis=1)
        if out.any() and outside == "refuse":
            at = np.floor(table + 0.5)                  # NaN compares false: a missing point is not outside
            bad = ((at < 0) | (at >= shape)).any(axis=2).any(axis=0)
            low, high = np.nanmin(column, axis=0), np.nanmax(column, axis=0)
            raise ValueError(
                f"{name}: {int(out.sum())} of the {len(marked)} voxels of its centerline at frame {t} lie outside "
                f"the {nz} planes x {ny} rows x {nx} columns of {tiff}. X is read as the column, Y as the row and "
                f"Z as the plane, counted from 0, a whole number being a voxel centre; at this frame Z spans "
                f"{low[0]:g} to {high[0]:g}, Y {low[1]:g} to {high[1]:g} and X {low[2]:g} to {high[2]:g}. "
                f"{int(bad.sum())} of the cell's {table.shape[1]} timepoints have a point outside the grid"
                + (f" (frames {', '.join(str(first + int(j)) for j in np.flatnonzero(bad)[:SHOWN])}"
                   f"{', ...' if bad.sum() > SHOWN else ''})" if bad.sum() else "")
                + ". Where that is a few points past an edge the centerline leaves the picture there: choose "
                "another t, or set params.outside: drop to draw the part inside (reason required). Where it is "
                "most of them, the cell was not traced in this hyperstack, or in a copy cut or scaled otherwise")
        marked = marked[~out]
        if radius:
            marked = (marked[:, None, :] + disc[None, :, :]).reshape(-1, 3)
            marked = marked[((marked >= 0) & (marked < shape)).all(axis=1)]
        if not len(marked):
            raise ValueError(f"{name}: no voxel of its centerline at frame {t} lies inside the {nz} planes x {ny} "
                             f"rows x {nx} columns of {tiff}: the cell was not traced in this hyperstack")
        voxels.append(marked)
        ids.append(np.full(len(marked), number, np.int64))
    return _Centerlines((nz, ny, nx), np.concatenate(ids), np.concatenate(voxels))
