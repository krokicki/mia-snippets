"""A Targettrack keypoint recording: one HDF5 file that holds a 3D+t movie as one group per time point, and the
tracks of its neurons as a table. The frames are read as one array with a t axis, the table as a points label on
the same grid.

Written for zenodo-10008744 (the training recordings of Park et al., Targettrack), `keypoint-tracking-data-<n>.h5`:

    /                 attrs C, W, H, D, T, N_neurons, pixel_scale, ...
    /<t>/frame        t = 0 .. T-1; uint8, stored (C, W, H, D) = (c, x, y, z), lzf, chunked
    /points           float32 (T, N_neurons + 1, 3): row t, column i = x, y, z of neuron i in frame t, NaN = not set
    /pointdat         the same layout: the rows Targettrack was given as annotations (none, or a few frames)

Two arrays, chosen by `params.table`:

- without it, the frames: `tczyx` (T, C, D, H, W). Frame t is the group named `t` as a decimal number, T the root
  attribute. A read looks one group up by its name and fetches the chunks under its box in one call; the root
  group's links are never listed (they lie all over the file: ~200 MiB of it for 1332 links);
- with it, the label: `tzyx` (T, D, H, W), 0 and at each set row of the table the number of its column, at the
  voxel (z, y, x) = floor((column 2, column 1, column 0) + 0.5). Row t of the table is frame t.

The README says what each of these rests on and what was measured on the pixels.
"""
import itertools
import operator

import h5py
import numpy as np

from mia_harness.api import IO, Array, Source

SPEC_VERSION = 1

NAME = "hdf5-targettrack-frames-points-i1197"
FRAME = "frame"                       # the dataset of a time point's group
STORED = "cxyz"                       # its storage order; the sizes are the root attributes below
SIZES = {"c": "C", "x": "W", "y": "H", "z": "D"}
FRAMES = "T"                          # the root attribute that counts the time points
TABLES = ("points", "pointdat")       # the root datasets a Targettrack file keeps positions in
COLUMNS = "xyz"                       # what a table's three numbers are, in the file's order
OUTSIDE = ("refuse", "drop")
LISTED = 8                            # rows named in an error


def _whole(value: object) -> int | None:
    """A root attribute as a whole number, or None when it is not one."""
    try:
        number = np.asarray(value)
        if number.size != 1 or number.dtype.kind not in "iu":
            return None
        return int(number.reshape(()))
    except (TypeError, ValueError):
        return None


def _grid(f: h5py.File, url: str) -> dict[str, int]:
    """T and the sizes c, x, y, z from the root attributes."""
    grid: dict[str, int] = {}
    for axis, name in [("t", FRAMES), *SIZES.items()]:
        n = _whole(f.attrs.get(name))
        if n is None or n < 1:
            offered = ", ".join(f"{k} = {_short(f.attrs[k])}" for k in sorted(f.attrs)) or "none"
            raise ValueError(f"{url} is not a Targettrack recording as {NAME} reads it: its root attribute {name!r} "
                             f"is {_short(f.attrs.get(name))}, not a whole number above 0 (the root attributes "
                             f"{FRAMES}, C, W, H, D give the frames and their size). Root attributes: {offered}")
        grid[axis] = n
    return grid


def _short(value: object) -> str:
    if value is None:
        return "missing"
    text = repr(value.tolist() if isinstance(value, (np.ndarray, np.generic)) else value)
    return text if len(text) <= 60 else text[:57] + "..."


def _frame(f: h5py.File, t: int, grid: dict[str, int], url: str) -> h5py.Dataset:
    """The dataset of time point t, checked against the root attributes."""
    name = f"{t}/{FRAME}"
    ds = f.get(name)
    if not isinstance(ds, h5py.Dataset):
        raise KeyError(f"{url} has no dataset {name!r}: its root attribute {FRAMES} = {grid['t']} says it holds the "
                       f"time points 0..{grid['t'] - 1}, each a group named by its number with a dataset {FRAME!r}")
    want = tuple(grid[a] for a in STORED)
    if tuple(ds.shape) != want or ds.dtype.kind not in "biu":
        raise ValueError(f"{url}: {name!r} is {ds.dtype} {list(ds.shape)}, not whole numbers stored "
                         f"(C, W, H, D) = {list(want)} as the root attributes say")
    return ds


def _selection(value: object, n: int, axis: str) -> int | range:
    """A region's entry for an axis of length n: an index, or the indices a slice names."""
    if isinstance(value, slice):
        return range(*value.indices(n))
    try:
        i = operator.index(value)
    except TypeError:
        raise TypeError(f"region[{axis!r}] is {value!r}, not an index or a slice") from None
    if not -n <= i < n:
        raise IndexError(f"region[{axis!r}] = {i} is outside 0..{n - 1}")
    return i % n


def _time(region: dict[str, int | slice], frames: int) -> int:
    """The frame a region names: `t` is one index (SPEC 2)."""
    value = region.get("t", 0 if frames == 1 else None)
    if value is None or isinstance(value, slice):
        raise ValueError(f"a read names one frame: region['t'] must be an index 0..{frames - 1}, got {value!r}")
    picked = _selection(value, frames, "t")
    assert isinstance(picked, int)
    return picked


class _Frames:
    """The movie: every `<t>/frame` of the file as one tczyx array."""

    def __init__(self, f: h5py.File, url: str, io: IO, grid: dict[str, int]) -> None:
        self._f, self._url, self._io, self._grid = f, url, io, grid
        first = _frame(f, 0, grid, url)
        last = grid["t"] - 1
        _frame(f, last, grid, url)
        if str(last + 1) in f:
            raise ValueError(f"{url}: the root attribute {FRAMES} = {grid['t']} says the time points are "
                             f"0..{last}, but the file has a group {str(last + 1)!r} too; which frames make the "
                             "series is not what the file says")
        self.axes: str = "tczyx"
        self.shape: tuple[int, ...] = tuple(grid[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype(first.dtype)
        self.voxel_size_nm: dict[str, float] | None = None    # pixel_scale is a ratio (1, 1, 4), not a size
        self.access: str = "chunk" if first.chunks else "frame"
        self._open: tuple[int, h5py.Dataset] = (0, first)

    def __del__(self) -> None:      # the harness never closes arrays; the file handle goes with the array
        try:
            self._f.close()
        except Exception:
            pass

    def _dataset(self, t: int) -> h5py.Dataset:
        if self._open[0] != t:
            ds = _frame(self._f, t, self._grid, self._url)
            if ds.dtype != self.dtype:
                raise ValueError(f"{self._url}: '{t}/{FRAME}' is {ds.dtype}, frame 0 is {self.dtype}")
            self._open = (t, ds)
        return self._open[1]

    def _fetch(self, ds: h5py.Dataset, picked: list[int | range]) -> None:
        """Bring the chunks under a box into the job's blocks with one call, so that chunks which lie side by
        side in the file are one request; h5py then reads them from there. Without it each chunk is its own."""
        many = getattr(self._io, "read_many", None)
        info = getattr(ds.id, "get_chunk_info_by_coord", None)
        if many is None or info is None or not ds.chunks:
            return
        touched = [sorted({i // size for i in ([p] if isinstance(p, int) else p)})
                   for p, size in zip(picked, ds.chunks)]
        reads: list[tuple[str, int, int]] = []
        for corner in itertools.product(*touched):
            chunk = info(tuple(i * size for i, size in zip(corner, ds.chunks)))
            if chunk.byte_offset is not None and chunk.size:      # a chunk never written has no bytes
                reads.append((self._url, int(chunk.byte_offset), int(chunk.byte_offset) + int(chunk.size)))
        if reads:
            many(reads)

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t = _time(region, self._grid["t"])
        picked = [_selection(region.get(a, slice(None)), self._grid[a], a) for a in STORED]
        kept = [a for a, p in zip(STORED, picked) if isinstance(p, range)]
        order = [kept.index(a) for a in "czyx" if a in kept]
        if any(isinstance(p, range) and len(p) == 0 for p in picked):
            empty = np.zeros([len(p) for p in picked if isinstance(p, range)], self.dtype)
            return empty.transpose(order)
        ds = self._dataset(t)
        index: list[int | slice] = []
        undo: list[slice] = []          # per kept axis: a slice that runs backwards is read forwards and turned
        for p in picked:
            if isinstance(p, int):
                index.append(p)
                continue
            forwards = p if p.step > 0 else p[::-1]
            index.append(slice(forwards.start, forwards.stop, forwards.step))
            undo.append(slice(None) if p.step > 0 else slice(None, None, -1))
        self._fetch(ds, picked)
        block = np.asarray(ds[tuple(index)])[tuple(undo)]
        return np.array(block.transpose(order), order="C")


class _Points:
    """The table: its set rows as ids at their voxels, one frame a read."""

    def __init__(self, grid: dict[str, int], frames: np.ndarray, voxels: np.ndarray, ids: np.ndarray) -> None:
        self._grid = grid
        self.axes: str = "tzyx"
        self.shape: tuple[int, ...] = tuple(grid[a] for a in self.axes)
        self.dtype: np.dtype = np.dtype("uint16" if int(ids.max()) <= 65535 else "uint32")
        self.voxel_size_nm: dict[str, float] | None = None
        self.access: str = "plane"      # the table is held from open: a read costs no bytes
        # rows by frame, and within a frame the highest id first, so that the lowest is written last and keeps
        # a voxel two neurons share
        by = np.lexsort((-ids, frames))
        self._voxels, self._ids = voxels[by], ids[by]
        self._starts: np.ndarray = np.searchsorted(frames[by], np.arange(grid["t"] + 1))

    def read(self, region: dict[str, int | slice]) -> np.ndarray:
        t = _time(region, self._grid["t"])
        picked = {a: _selection(region.get(a, slice(None)), self._grid[a], a) for a in "zyx"}
        rows = slice(int(self._starts[t]), int(self._starts[t + 1]))
        voxels, ids = self._voxels[rows], self._ids[rows]
        inside = np.ones(len(ids), bool)
        places: list[np.ndarray] = []
        for column, a in enumerate("zyx"):
            p, v = picked[a], voxels[:, column]
            if isinstance(p, int):
                inside &= v == p
                continue
            if len(p) == 0:
                inside[:] = False
                places.append(np.zeros(len(ids), np.int64))
                continue
            at = (v - p.start) // p.step
            inside &= ((v - p.start) % p.step == 0) & (at >= 0) & (at < len(p))
            places.append(at)
        out = np.zeros([len(p) for p in picked.values() if isinstance(p, range)], self.dtype)
        if places:
            out[tuple(at[inside] for at in places)] = ids[inside]
        elif inside.any():
            out[()] = ids[inside][-1]
        return out


def _table(f: h5py.File, key: object, grid: dict[str, int], outside: str, url: str) -> _Points:
    ds = f.get(key) if isinstance(key, str) and key else None
    if not isinstance(ds, h5py.Dataset) or ds.dtype.kind != "f" or ds.ndim != 3 or ds.shape[0] != grid["t"] \
            or ds.shape[2] != len(COLUMNS):
        found = "" if ds is None else (f" ({key!r} is {ds.dtype} {list(ds.shape)})" if isinstance(ds, h5py.Dataset)
                                       else f" ({key!r} is a group)")
        raise ValueError(f"params.table {key!r} is not a table of positions of {url}{found}: a root dataset of "
                         f"floats shaped (T, columns, 3) with T = {grid['t']}. {_offers(f, grid)}")
    table = np.asarray(ds[()], np.float64)
    finite = np.isfinite(table)
    is_set = finite.all(axis=2)
    if not is_set.any():
        raise ValueError(f"params.table {key!r}: no row of {key!r} is set in {url} (every position is NaN), so it "
                         f"marks nothing. {_offers(f, grid)}")
    partly = finite.any(axis=2) & ~is_set
    if partly.any():
        raise ValueError(f"{url}: {int(partly.sum())} rows of {key!r} have some of x, y, z and not all, e.g. "
                         f"{_rows(table, partly)}; a row is a position (three numbers) or not set (three NaN)")
    if is_set[:, 0].any():
        raise ValueError(f"{url}: column 0 of {key!r} is set in {int(is_set[:, 0].sum())} frames, e.g. "
                         f"{_rows(table, is_set & (np.arange(table.shape[1]) == 0))}. A neuron's id is the number "
                         "of its column and 0 is the label's background, the column Targettrack leaves empty")
    frames, ids = np.nonzero(is_set)
    # the file's numbers are indices along (x, y, z) with a voxel's centre at the whole number
    voxels = np.floor(table[frames, ids] + 0.5).astype(np.int64)[:, ::-1]       # (z, y, x)
    limits = np.array([grid[a] for a in "zyx"])
    out = ((voxels < 0) | (voxels >= limits)).any(axis=1)
    if out.any() and outside != "drop":
        mask = np.zeros(is_set.shape, bool)
        mask[frames[out], ids[out]] = True
        raise ValueError(f"{url}: {int(out.sum())} of the {len(ids)} set rows of {key!r} lie outside the frames' "
                         f"grid (x, y, z) = {[grid[a] for a in COLUMNS]}, in {len(np.unique(frames[out]))} frames and "
                         f"the columns {_runs(np.unique(ids[out]))}, e.g. {_rows(table, mask)}. A position goes to "
                         "the voxel floor(x + 0.5), floor(y + 0.5), floor(z + 0.5). `outside: drop` leaves such "
                         "rows unmarked (with a reason in the binding); refused otherwise, because a table that "
                         "leaves the grid may be on another grid altogether")
    keep = ~out
    if not keep.any():
        raise ValueError(f"{url}: every set row of {key!r} lies outside the frames' grid (x, y, z) = "
                         f"{[grid[a] for a in COLUMNS]}; the table is not on this grid")
    return _Points(grid, frames[keep], voxels[keep], ids[keep])


def _rows(table: np.ndarray, mask: np.ndarray) -> str:
    """The first rows of a mask over (frame, column), as text."""
    where = np.argwhere(mask)[:LISTED]
    shown = "; ".join(f"frame {t} column {i}: {[round(float(v), 3) for v in table[t, i]]}" for t, i in where)
    return shown + ("; ..." if int(mask.sum()) > LISTED else "")


def _runs(numbers: np.ndarray) -> str:
    """Sorted whole numbers as runs: 1..3, 7."""
    runs: list[str] = []
    values = [int(v) for v in numbers]
    for _, group in itertools.groupby(enumerate(values), lambda pair: pair[1] - pair[0]):
        run = [v for _, v in group]
        runs.append(str(run[0]) if len(run) == 1 else f"{run[0]}..{run[-1]}")
    return ", ".join(runs[:LISTED]) + (", ..." if len(runs) > LISTED else "")


def _offers(f: h5py.File, grid: dict[str, int]) -> str:
    """What `table` may be: the datasets a Targettrack file keeps positions in, with what each holds."""
    lines: list[str] = []
    for name in TABLES:
        ds = f.get(name)
        if not isinstance(ds, h5py.Dataset):
            lines.append(f"{name!r}: not in the file")
            continue
        if ds.dtype.kind != "f" or ds.ndim != 3 or ds.shape[0] != grid["t"] or ds.shape[2] != len(COLUMNS):
            lines.append(f"{name!r}: {ds.dtype} {list(ds.shape)}, not a table of positions")
            continue
        is_set = np.isfinite(np.asarray(ds[()], np.float64)).all(axis=2)
        if not is_set.any():
            lines.append(f"{name!r}: {ds.dtype} {list(ds.shape)}, no row set (all NaN)")
            continue
        lines.append(f"{name!r}: {ds.dtype} {list(ds.shape)}, {int(is_set.sum())} rows set, in "
                     f"{int(is_set.any(axis=1).sum())} of {grid['t']} frames ({_runs(np.flatnonzero(is_set.any(axis=1)))})"
                     f" and the columns {_runs(np.flatnonzero(is_set.any(axis=0)))}")
    return ("The file offers (`table`: the name of a root dataset; row t = frame t, column i = neuron i, the three "
            "numbers x, y, z in voxels of the frames' (W, H, D) = "
            f"{[grid[a] for a in COLUMNS]}, NaN where not set): " + "; ".join(lines)
            + ". Without `table` the array is the movie itself.")


def open_array(src: Source, io: IO) -> Array:
    params = dict(src.params)
    if len(src.urls) != 1 or "::" in src.urls[0]:
        raise ValueError(f"{NAME} reads one recording, a plain url of one HDF5 file (the time points are groups of "
                         f"the file, not files); got {len(src.urls)} urls: {list(src.urls)[:3]}")
    url = src.urls[0]
    outside = params.get("outside", OUTSIDE[0])
    if outside not in OUTSIDE:
        raise ValueError(f"params.outside {outside!r} is not one of {list(OUTSIDE)}")
    if "outside" in params and "table" not in params:
        raise ValueError("params.outside says what becomes of a table's rows outside the grid; it needs "
                         "params.table (without `table` the array is the movie)")
    f = h5py.File(io.open(url), "r")
    try:
        grid = _grid(f, url)
        if "table" not in params:
            return _Frames(f, url, io, grid)
        points = _table(f, params["table"], grid, outside, url)
    except BaseException:
        f.close()
        raise
    f.close()
    return points
