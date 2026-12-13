"""A label only: one or more MRC density maps of one grid, each cut at a contour level, as a `zyx` mask.

A deposit that shows its segmentation as surfaces often stores it as density: one float map per structure on the
tomogram's grid (a network's output, a filtered copy of the tomogram erased to one structure, an average pasted back
at its particles), drawn at a contour level in the viewer. The mask of such a map is the voxels at or above that
level. The level is not in the MRC; the binding states it per map (`levels`), on the depositor's evidence.

    value[z, y, x] of map k >= levels[k]   ->   k + 1   (the map's 1-based position in `urls`)
    in no map                              ->   0

A voxel at or above the level in several maps takes the first of them. `open_array` reads each map's 1024-byte
header and no voxel; `read` fetches, per map and section, one range holding the rows it is asked for.
"""
import math
import struct
from pathlib import Path
from typing import BinaryIO

import numpy as np

from mia_harness.api import IO, Array, NeedsFetch, Source

SPEC_VERSION = 1

MODES = {1: "i2", 2: "f4", 6: "u2", 12: "f2"}   # MRC2014 mode -> dtype. Mode 0 is left out: see _Map
MAPS_MAX = 255                                   # ids are uint8
Index = int | slice


class _Ranged:
    """A file read by range through `io.open`; the handle is io's, which closes it."""

    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh

    def read(self, offset: int, n: int) -> bytes:
        self._fh.seek(offset)
        return self._fh.read(n)

    def size(self) -> int:
        return self._fh.seek(0, 2)


class _Staged:
    """A file `io.fetch` staged whole, opened for each read so that no handle outlives one."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self, offset: int, n: int) -> bytes:
        with open(self._path, "rb") as f:
            f.seek(offset)
            return f.read(n)

    def size(self) -> int:
        return self._path.stat().st_size


class _Map:
    """One MRC volume: its header, and rows of a section by one range read."""

    def __init__(self, file: _Ranged | _Staged, url: str) -> None:
        self._file, self.url = file, url
        h = file.read(0, 1024)
        if len(h) < 1024:
            raise ValueError(f"{url}: {len(h)} bytes, too short for an MRC header")
        order = ">" if h[212] == 0x11 else "<"                      # MACHST: 0x44 little, 0x11 big
        nx, ny, nz, mode = struct.unpack_from(order + "4i", h, 0)
        mx, my, mz, *cell = struct.unpack_from(order + "3i3f", h, 28)
        maps = struct.unpack_from(order + "3i", h, 64)
        lo, hi, mean = struct.unpack_from(order + "3f", h, 76)
        (nsymbt,) = struct.unpack_from(order + "i", h, 92)
        if mode == 0:
            # Mode 0 is int8 by MRC2014 and uint8 in files IMOD wrote, by a header stamp or by nothing at all
            # (mrc-http-3's `mode0`): a level cannot be compared before that is settled, and no such map was met.
            raise ValueError(f"{url}: MRC mode 0 (8-bit, signed or unsigned by the writer) is not read by this "
                             f"snippet; it reads modes {sorted(MODES)}")
        if mode not in MODES:
            raise ValueError(f"{url}: not an MRC map this snippet reads (n = {nx, ny, nz}, mode {mode}; modes "
                             f"{sorted(MODES)}); every url must be an MRC density map")
        if min(nx, ny, nz) < 1 or nsymbt < 0:
            raise ValueError(f"{url}: bad MRC header: n = {nx, ny, nz}, nsymbt = {nsymbt}")
        if maps != (1, 2, 3):
            raise ValueError(f"{url}: unsupported axis order mapc/mapr/maps = {maps}, only 1 2 3")
        self._dtype = np.dtype(order + MODES[mode])
        self.shape: tuple[int, int, int] = (nz, ny, nx)
        self._data = 1024 + nsymbt
        end = self._data + nx * ny * nz * self._dtype.itemsize
        if file.size() < end:
            raise ValueError(f"{url}: file too short: {file.size()} bytes, header says data ends at {end}")
        # dmin, dmax, dmean as the writer left them; dmax <= dmin is MRC2014's way to say they were not computed
        self.stated: tuple[float, float, float] | None = (
            (lo, hi, mean) if math.isfinite(lo) and math.isfinite(hi) and hi > lo else None)
        # cell is in Å over m samples (MRC2014); fall back to n when m is unset. As mrc-http-3 reports it.
        n = [m if m > 0 else k for m, k in zip((mx, my, mz), (nx, ny, nz))]
        self.voxel_size_nm: dict[str, float] | None = (
            {a: c / k / 10 for a, c, k in zip("xyz", cell, n)} if all(c > 0 for c in cell) else None)

    def describe(self) -> str:
        nz, ny, nx = self.shape
        stated = ("header states no value range" if self.stated is None else
                  "header min {:g}, max {:g}, mean {:g}".format(*self.stated))
        return f"{self.url} ({nx} x {ny} x {nz}, {self._dtype.name}, {stated})"

    def rows(self, k: int, lo: int, hi: int) -> np.ndarray:
        """Rows lo..hi (end excluded) of section k, every column: one range."""
        nx = self.shape[2]
        row = nx * self._dtype.itemsize
        data = self._file.read(self._data + (k * self.shape[1] + lo) * row, (hi - lo) * row)
        if len(data) != (hi - lo) * row:
            raise ValueError(f"{self.url}: {len(data)} bytes for rows {lo}..{hi} of section {k}, expected "
                             f"{(hi - lo) * row}")
        return np.frombuffer(data, self._dtype).reshape(hi - lo, nx)


class _Mask:
    """zyx ids: 0, or the 1-based position of the first map whose value is at or above its level."""
    axes: str = "zyx"
    access: str = "chunk"       # rows of a section are one range per map; a whole plane is never needed
    dtype: np.dtype = np.dtype("uint8")

    def __init__(self, maps: list[_Map], levels: list[float]) -> None:
        self._maps, self._levels = maps, levels
        self.shape: tuple[int, ...] = maps[0].shape
        self.voxel_size_nm: dict[str, float] | None = maps[0].voxel_size_nm

    def _plane(self, k: int, rows: np.ndarray, cols: np.ndarray) -> np.ndarray:
        out = np.zeros((rows.size, cols.size), self.dtype)
        if not out.size:
            return out
        lo, hi = int(rows.min()), int(rows.max()) + 1
        for n in range(len(self._maps), 0, -1):                  # last map first: the first map is written last
            block = self._maps[n - 1].rows(k, lo, hi)
            values = block[np.ix_(rows - lo, cols)].astype(np.float64)      # every mode is exact as float64
            out[values >= self._levels[n - 1]] = n                           # NaN compares false: background
        return out

    def read(self, region: dict[str, Index]) -> np.ndarray:
        nz, ny, nx = self.shape
        z, y, x = (region.get(a, slice(None)) for a in self.axes)
        planes, rows, cols = np.arange(nz)[z], np.arange(ny)[y], np.arange(nx)[x]    # an int out of range raises
        ys, xs = np.atleast_1d(rows), np.atleast_1d(cols)
        if planes.ndim == 0:
            return self._plane(int(planes), ys, xs).reshape(rows.shape + cols.shape)
        out = np.zeros(planes.shape + rows.shape + cols.shape, self.dtype)
        for n, k in enumerate(planes.tolist()):
            out[n] = self._plane(k, ys, xs).reshape(rows.shape + cols.shape)
        return out


def _map(io: IO, url: str) -> _Map:
    try:
        return _Map(_Ranged(io.open(url)), url)
    except NeedsFetch:          # a server without Range, a deflated zip member: stage the whole file
        return _Map(_Staged(io.fetch(url)), url)


def open_array(src: Source, io: IO) -> Array:
    if not 1 <= len(src.urls) <= MAPS_MAX:
        raise ValueError(f"this snippet reads 1 to {MAPS_MAX} urls, one MRC density map each, got {len(src.urls)}")
    maps = [_map(io, url) for url in src.urls]
    offered = "; ".join(f"{n}: {m.describe()}" for n, m in enumerate(maps, 1))
    if len({m.shape for m in maps}) != 1:
        raise ValueError(f"the maps of one label must have one grid, and these differ: {offered}")
    levels = src.params.get("levels")
    if (not isinstance(levels, list) or len(levels) != len(maps)
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in levels)):
        raise ValueError(f"params.levels must be a list of {len(maps)} finite numbers, the contour level of each "
                         f"url in the urls' order (a voxel is in a map's mask when its value >= the level), got "
                         f"{levels!r}. An MRC states no level: take each from what the depositor drew or wrote "
                         f"(a viewer session, the methods), within the map's range. The maps: {offered}")
    for n, (m, level) in enumerate(zip(maps, levels), 1):
        if m.stated is not None and not m.stated[0] < level <= m.stated[1]:
            what = "no voxel" if level > m.stated[1] else "every voxel"
            raise ValueError(f"params.levels[{n - 1}] = {level!r} is outside the range url {n} states (min "
                             f"{m.stated[0]:g} < level <= max {m.stated[1]:g}): {what} would be in its mask. The "
                             f"levels are in the urls' order; a level belongs to one map. The maps: {offered}")
    return _Mask(maps, [float(v) for v in levels])
